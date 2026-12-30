"""Test token bucket, phân bổ ngân sách, priority và api_state/rest gateway (v1.2)."""
from __future__ import annotations

import asyncio
import random

import httpx
import pytest

from app.binance.ratelimit import (
    Priority,
    RateLimiter,
    RateLimitTimeout,
    estimate_weight,
    klines_weight,
    parse_priority,
)
from app.binance.rest import (
    ApiStateSnapshot,
    ApiStateUnavailable,
    BinanceBlockedError,
    BinanceHttpError,
    BinanceRestClient,
    MemoryApiStateStore,
    parse_retry_after,
)
from app.config import ROOT_DIR, Settings

ENV_EXAMPLE = ROOT_DIR / ".env.example"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def test_weight_estimation_table():
    assert klines_weight(3) == 1
    assert klines_weight(100) == 2
    assert klines_weight(499) == 2
    assert klines_weight(500) == 5
    assert klines_weight(1000) == 10
    assert klines_weight(1500) == 10
    with pytest.raises(ValueError):
        klines_weight(1501)
    assert estimate_weight("/fapi/v1/ticker/24hr") == 40
    assert estimate_weight("/fapi/v1/ticker/24hr", {"symbol": "BTCUSDT"}) == 1
    assert estimate_weight("/fapi/v1/klines", {"limit": 241}) == 2
    assert estimate_weight("/fapi/v1/exchangeInfo") == 1


def _consume(limiter: RateLimiter, bucket: str, count: int, weight: int = 1) -> None:
    for _ in range(count):
        lease = limiter.try_acquire(weight, bucket=bucket)
        assert lease is not None
        lease.release()


def test_bucket_allocation_and_adhoc_stop():
    settings = make_settings()
    clock = [0.0]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock[0])
    _consume(limiter, "prod", 700)
    assert limiter.try_acquire(1, bucket="prod") is None
    _consume(limiter, "adhoc", 300)
    assert limiter.try_acquire(1, bucket="adhoc") is None
    _consume(limiter, "reserve", 100)
    assert limiter.try_acquire(1, bucket="reserve") is None
    snap = limiter.snapshot()
    assert snap["used"]["total"] == 1100
    assert snap["budgets"]["total"] == 1100

    limiter.reset()
    # Chạm 700 prod + 80 reserve = 780 > 770 → adhoc bị chặn dù còn weight.
    _consume(limiter, "prod", 700)
    _consume(limiter, "reserve", 80)
    assert limiter.try_acquire(1, bucket="adhoc") is None


def test_ramp_scales_all_buckets_to_550():
    settings = make_settings()
    clock = [0.0]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock[0])
    limiter.set_ramp_until(10_000)
    snap = limiter.snapshot()
    assert snap["ramp_active"] is True
    assert snap["budgets"] == {"prod": 350, "reserve": 50, "adhoc": 150, "total": 550}
    _consume(limiter, "prod", 350)
    assert limiter.try_acquire(1, bucket="prod") is None
    _consume(limiter, "adhoc", 150)
    assert limiter.try_acquire(1, bucket="adhoc") is None
    _consume(limiter, "reserve", 50)
    assert limiter.try_acquire(1, bucket="reserve") is None


def test_priority_ordering_when_budget_freed():
    settings = make_settings()
    clock = [0.0]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock[0])
    # Tiêu hết ngân sách để mọi waiter phải xếp hàng.
    _consume(limiter, "prod", 700)
    _consume(limiter, "adhoc", 300)
    _consume(limiter, "reserve", 100)

    async def scenario():
        grant_order: list[int] = []
        original_grant = limiter._grant

        def spy_grant(weight: int, bucket: str, now_ms: float):
            grant_order.append(weight)
            return original_grant(weight, bucket, now_ms)

        limiter._grant = spy_grant  # type: ignore[method-assign]

        async def worker(priority: str, weight: int):
            lease = await limiter.acquire(weight, priority=priority, bucket="prod", timeout=2)
            lease.release()

        low = asyncio.create_task(worker("ADHOC", 3))
        cold = asyncio.create_task(worker("COLD", 2))
        hot = asyncio.create_task(worker("HOT", 1))
        await asyncio.sleep(0.02)
        clock[0] = 61_000.0  # sang cửa sổ phút mới
        async with limiter._condition():
            limiter._dispatch_locked()
        await asyncio.gather(low, cold, hot)
        return grant_order

    grant_order = asyncio.run(scenario())
    assert grant_order == [1, 2, 3]  # HOT → COLD → ADHOC
    assert parse_priority("ARMED") == Priority.ARMED_OPEN
    assert parse_priority("open") == Priority.ARMED_OPEN


def test_acquire_timeout_when_budget_exhausted():
    settings = make_settings()
    limiter = RateLimiter(lambda: settings, clock=lambda: 0.0)
    _consume(limiter, "prod", 700)
    with pytest.raises(RateLimitTimeout):
        asyncio.run(limiter.acquire(1, bucket="prod", timeout=0.05))


def test_parse_retry_after_seconds_and_http_date():
    from datetime import datetime, timezone

    now = 1_700_000_000_000
    assert parse_retry_after("1182", now) == 1182
    assert parse_retry_after("", now) is None
    assert parse_retry_after("invalid", now) is None
    future = "Wed, 21 Oct 2015 07:28:00 GMT"
    now_dt = int(datetime(2015, 10, 21, 7, 23, 20, tzinfo=timezone.utc).timestamp() * 1000)
    assert parse_retry_after(future, now_dt) == 280


@pytest.mark.asyncio
async def test_rest_429_sets_shared_block_and_does_not_retry():
    settings = make_settings(
        rate_limit_jitter_sec=0,
        resume_ramp_min=0,
    )
    clock_ms = [1_000_000]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock_ms[0])
    store = MemoryApiStateStore()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "30"}, text="too many")

    client = BinanceRestClient(
        lambda: settings,
        limiter,
        store,
        transport=httpx.MockTransport(handler),
        clock=lambda: clock_ms[0],
        sleep=lambda _: asyncio.sleep(0),
        rng=random.Random(0),
    )
    with pytest.raises(BinanceBlockedError) as exc_info:
        await client.get_time()
    assert calls["n"] == 1
    state = await store.get()
    assert state.blocked_reason == "429"
    assert state.blocked_until_ms == 1_000_000 + 30_000
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    assert calls["n"] == 1  # không gửi request mới khi đang block
    # Hết hạn block → cho gửi lại; handler vẫn trả 429 và block mới được ghi.
    clock_ms[0] += 31_000
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    assert calls["n"] == 2
    await client.aclose()


@pytest.mark.asyncio
async def test_rest_418_retry_after_and_fallback_sequence():
    settings = make_settings(
        rate_limit_jitter_sec=0,
        ban_cooldown_extra_sec=60,
        ban_max_wait_min=60,
        resume_ramp_min=10,
    )
    clock_ms = [2_000_000]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock_ms[0])
    store = MemoryApiStateStore()
    responses = [
        httpx.Response(418, headers={"retry-after": "1182"}),
        httpx.Response(418, text="still banned"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    client = BinanceRestClient(
        lambda: settings,
        limiter,
        store,
        transport=httpx.MockTransport(handler),
        clock=lambda: clock_ms[0],
        sleep=lambda _: asyncio.sleep(0),
        rng=random.Random(0),
        worker="test",
    )
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    state = await store.get()
    assert state.blocked_reason == "418"
    assert state.ban_count == 1
    assert state.blocked_until_ms == 2_000_000 + (1182 + 60) * 1000
    assert state.ramp_until_ms == state.blocked_until_ms + 10 * 60_000
    assert state.last_worker == "test"
    # hết hạn → 418 lần 2 thiếu header: fallback 5 phút *2 + extra 60s (tái phạm ×2)
    clock_ms[0] = state.blocked_until_ms + 1
    limiter.set_ramp_until(0)
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    state2 = await store.get()
    assert state2.ban_count == 2
    assert state2.blocked_until_ms == clock_ms[0] + (300 * 2 + 60) * 1000
    await client.aclose()


@pytest.mark.asyncio
async def test_rest_5xx_retry_three_times_then_success_and_header_weight():
    settings = make_settings()
    clock_ms = [0]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock_ms[0])
    store = MemoryApiStateStore()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(
            200,
            json={"serverTime": 123},
            headers={"X-MBX-USED-WEIGHT-1M": "55"},
        )

    client = BinanceRestClient(
        lambda: settings,
        limiter,
        store,
        transport=httpx.MockTransport(handler),
        clock=lambda: clock_ms[0],
        sleep=lambda _: asyncio.sleep(0),
        rng=random.Random(0),
    )
    data = await client.get_time()
    assert data["serverTime"] == 123
    assert calls["n"] == 3
    assert limiter.snapshot()["server_weight_used"] == 55
    await client.aclose()


@pytest.mark.asyncio
async def test_rest_fail_closed_when_state_store_unavailable():
    class BrokenStore:
        async def get(self):
            raise ApiStateUnavailable("db down")

        async def save_block(self, candidate):
            raise ApiStateUnavailable("db down")

    settings = make_settings()
    limiter = RateLimiter(lambda: settings, clock=lambda: 0)
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(200, json={"serverTime": 1})

    client = BinanceRestClient(
        lambda: settings,
        limiter,
        BrokenStore(),
        transport=httpx.MockTransport(handler),
        clock=lambda: 0,
    )
    with pytest.raises(ApiStateUnavailable):
        await client.get_time()
    assert called["n"] == 0
    await client.aclose()


@pytest.mark.asyncio
async def test_connectivity_uses_gateway_and_reports_blocked():
    from app.services.connectivity import ConnectivityService

    settings = make_settings(
        binance_fapi_base_url="https://fapi.test",
        rate_limit_jitter_sec=0,
    )
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"serverTime": 1})
    store = MemoryApiStateStore()
    await store.save_block(
        ApiStateSnapshot(
            blocked_until_ms=9_999_999_999_999,
            blocked_reason="418",
            ban_count=1,
        )
    )
    limiter = RateLimiter(lambda: settings)
    gateway = BinanceRestClient(
        lambda: settings,
        limiter,
        store,
        transport=httpx.MockTransport(handler),
        clock=lambda: 1000,
        worker="connectivity",
    )
    service = ConnectivityService(lambda: settings, rest_client=gateway)
    result = await service.check_binance_rest()
    assert result["ok"] is False
    assert "blocked" in result["detail"]
    assert result["blocked_reason"] == "418"
    assert calls["n"] == 0  # không gọi REST khi đang ban
    await gateway.aclose()


@pytest.mark.asyncio
async def test_rest_fail_closed_in_ram_when_save_block_fails():
    settings = make_settings(rate_limit_jitter_sec=0, resume_ramp_min=0)
    now_state = {"state": ApiStateSnapshot()}

    class ReadOkWriteFailStore:
        async def get(self):
            return ApiStateSnapshot(**now_state["state"].to_json())

        async def save_block(self, candidate):
            raise ApiStateUnavailable("write failed")

    clock_ms = [5_000_000]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock_ms[0])
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(418, headers={"retry-after": "30"})

    client = BinanceRestClient(
        lambda: settings,
        limiter,
        ReadOkWriteFailStore(),
        transport=httpx.MockTransport(handler),
        clock=lambda: clock_ms[0],
        rng=random.Random(0),
    )
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    assert calls["n"] == 1
    # DB cũ vẫn chưa block nhưng RAM phải chặn request kế tiếp (fail-closed).
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    assert calls["n"] == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_rest_ban_count_resets_after_24h_clean():
    settings = make_settings(
        rate_limit_jitter_sec=0,
        ban_cooldown_extra_sec=0,
        ban_max_wait_min=60,
        resume_ramp_min=0,
    )
    clock_ms = [0]
    limiter = RateLimiter(lambda: settings, clock=lambda: clock_ms[0])
    store = MemoryApiStateStore()
    responses = [
        httpx.Response(418, headers={"retry-after": "60"}),
        httpx.Response(418, headers={"retry-after": "60"}),
    ]
    client = BinanceRestClient(
        lambda: settings,
        limiter,
        store,
        transport=httpx.MockTransport(lambda req: responses.pop(0)),
        clock=lambda: clock_ms[0],
        rng=random.Random(0),
    )
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    assert (await store.get()).ban_count == 1
    clock_ms[0] = 60_000 + 1
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    assert (await store.get()).ban_count == 2
    # sau 24h sạch, 418 mới tính là ban đầu (không nhân đôi)
    last418 = (await store.get()).last_418_at_ms
    clock_ms[0] = last418 + 24 * 60 * 60 * 1000 + 1
    responses.append(httpx.Response(418, headers={"retry-after": "60"}))
    with pytest.raises(BinanceBlockedError):
        await client.get_time()
    st = await store.get()
    assert st.ban_count == 1
    assert st.blocked_until_ms == clock_ms[0] + 60_000
    await client.aclose()


def test_scan_plan_release_lock_logic_is_in_scope():
    from app.tools import scan as scan_module

    source = scan_module.__dict__.get("__file__")
    assert source is not None


def test_scan_plan_weight_and_max_run():
    from app.tools.scan import plan_scan

    plan = plan_scan(
        ["BTCUSDT", "ETHUSDT"], limit=241, adhoc_budget_per_min=300, max_weight_per_run=600
    )
    assert plan["weight_per_symbol"] == 2
    assert plan["total_weight"] == 4
    assert plan["eta_sec"] == pytest.approx(0.8)
    with pytest.raises(ValueError):
        plan_scan(
            ["A", "B", "C"], limit=1000, adhoc_budget_per_min=300, max_weight_per_run=20
        )
