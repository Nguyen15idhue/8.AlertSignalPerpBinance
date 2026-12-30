from __future__ import annotations

import asyncio
import json
import random
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.binance.ratelimit import RateLimiter
from app.binance.rest import (
    ApiStateSnapshot,
    ApiStateUnavailable,
    BinanceBlockedError,
    BinanceNetworkError,
    BinanceRestClient,
    MemoryApiStateStore,
)
from app.binance.ws import MarkPriceStore, MarkPriceStream, parse_mark_price_message
from app.config import ROOT_DIR, Settings
from app.services.token_info import TokenInfoService
from app.tools.scan import _parse_symbols, plan_scan

ENV_EXAMPLE = ROOT_DIR / ".env.example"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def test_ws_parser_garbage_mixed_frames_never_throws():
    garbage = [
        "",
        "   ",
        "null",
        "{}",
        "[]",
        b"\xff\xfe\x00",
        json.dumps([{"s": "", "p": "1"}, {"s": None, "p": "x"}, {"s": "A", "p": "NaN"}]),
        json.dumps([{"s": "BTCUSDT", "p": "bad", "i": "1", "r": "x", "T": "bad"}]),
        json.dumps([{"s": "OKUSDT", "p": "12.5", "i": "12.0", "r": "0.0001", "T": 99}]),
        "🐛 not json",
    ]
    calls = 0
    for raw in garbage:
        out = parse_mark_price_message(raw, received_at_ms=1000 + calls)
        calls += 1
        assert isinstance(out, list)
    good = parse_mark_price_message(garbage[8], received_at_ms=2000)
    assert len(good) == 1 and good[0].symbol == "OKUSDT"
    assert good[0].mark == 12.5


@pytest.mark.asyncio
async def test_stream_continues_after_garbage_and_reconnect():
    stop = asyncio.Event()
    connections = {"n": 0}

    async def handler(websocket):
        connections["n"] += 1
        await websocket.send("garbage")
        await websocket.send(json.dumps([{"s": "XUSDT", "p": "abc"}]))
        await websocket.send(json.dumps([{"s": "XUSDT", "p": "2.5", "i": "2.4", "r": "0", "T": 1}]))
        await asyncio.sleep(0.02)

    from websockets.asyncio.server import serve

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = make_settings(
            binance_ws_base_url=f"ws://127.0.0.1:{port}",
            ws_reconnect_max_sec=1,
        )
        store = MarkPriceStore()
        stream = MarkPriceStream(lambda: settings, store)
        await asyncio.wait_for(stream.run_once(stop), timeout=4)
        assert store.get("XUSDT").mark == 2.5
        assert stream.connected is False
        # Chạy lần 2 → reconnect tiếp, không throw
        await asyncio.wait_for(stream.run_once(stop), timeout=4)
        assert connections["n"] >= 2


@pytest.mark.asyncio
async def test_rest_timeout_retries_max_three_then_network_error():
    settings = make_settings(rate_limit_jitter_sec=0)
    limiter = RateLimiter(lambda: settings, clock=lambda: 0.0)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("slow")

    client = BinanceRestClient(
        lambda: settings,
        limiter,
        MemoryApiStateStore(),
        transport=httpx.MockTransport(handler),
        clock=lambda: 0,
        sleep=lambda _: asyncio.sleep(0),
        rng=random.Random(0),
    )
    with pytest.raises(BinanceNetworkError):
        await client.get_time()
    assert calls["n"] == 4  # 1 gốc + 3 retry, không loop vô hạn
    await client.aclose()


@pytest.mark.asyncio
async def test_block_shared_across_clients_and_restart_no_http_no_time():
    settings = make_settings(rate_limit_jitter_sec=0, resume_ramp_min=10)
    store = MemoryApiStateStore()
    clock = [3_000_000]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(418, headers={"retry-after": "120"})
        return httpx.Response(200, json={"serverTime": clock[0]})

    limiter1 = RateLimiter(lambda: settings, clock=lambda: clock[0])
    c1 = BinanceRestClient(
        lambda: settings,
        limiter1,
        store,
        transport=httpx.MockTransport(handler),
        clock=lambda: clock[0],
        rng=random.Random(0),
        worker="one",
    )
    with pytest.raises(BinanceBlockedError):
        await c1.get_time()
    assert calls["n"] == 1
    blocked = await store.get()
    assert blocked.blocked_reason == "418"
    assert blocked.ramp_until_ms == blocked.blocked_until_ms + 10 * 60_000

    # Client mới sau restart đọc cùng api_state → dừng, không gọi /time/REST
    limiter2 = RateLimiter(lambda: settings, clock=lambda: clock[0])
    c2 = BinanceRestClient(
        lambda: settings,
        limiter2,
        store,
        transport=httpx.MockTransport(handler),
        clock=lambda: clock[0],
    )
    with pytest.raises(BinanceBlockedError):
        await c2.get_time()
    assert calls["n"] == 1
    assert limiter2.snapshot()["ramp_active"] is True
    assert limiter2.snapshot()["budgets"]["total"] == 550

    # Hết block nhưng còn ramp: phải set ramp 50%/10', request được phép 1 lần
    clock[0] = blocked.blocked_until_ms + 1
    data = await c2.get_time()
    assert data["serverTime"] == clock[0]
    assert calls["n"] == 2
    # Trong ramp không thể vượt 550 weight
    limiter2.reset()
    limiter2.set_ramp_until(blocked.ramp_until_ms)
    snap = limiter2.snapshot()
    assert snap["budgets"]["prod"] == 350
    assert snap["budgets"]["reserve"] == 50
    assert snap["budgets"]["adhoc"] == 150
    await c1.aclose()
    await c2.aclose()


@pytest.mark.asyncio
async def test_api_state_unavailable_fails_closed_on_restart():
    class BrokenStore:
        async def get(self):
            raise ApiStateUnavailable("mysql restarting")

        async def save_block(self, candidate):
            raise ApiStateUnavailable("mysql restarting")

    settings = make_settings()
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(200, json={"serverTime": 1})

    client = BinanceRestClient(
        lambda: settings,
        RateLimiter(lambda: settings, clock=lambda: 0),
        BrokenStore(),
        transport=httpx.MockTransport(handler),
        clock=lambda: 0,
    )
    with pytest.raises(ApiStateUnavailable):
        await client.get_time()
    assert called["n"] == 0
    await client.aclose()


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _FakeTokenSession:
    def __init__(self, symbols, cache):
        self.symbols = symbols
        self.cache = cache
        self.mappings: dict[str, Any] = {}
        self.committed = 0
        self.added: list[Any] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, stmt):
        txt = str(stmt)
        if "FROM symbols" in txt:
            return _FakeResult(self.symbols)
        return _FakeResult([])

    async def get(self, cls, key):
        name = getattr(cls, "__name__", "")
        if name == "TokenInfoCache":
            return self.cache.get(key)
        return self.mappings.get(key)

    def add(self, obj):
        self.added.append(obj)
        name = getattr(type(obj), "__name__", "")
        if name == "TokenInfoCache":
            self.cache[obj.source] = obj
        elif name == "CoinMapping":
            self.mappings[obj.base_asset] = obj

    async def commit(self):
        self.committed += 1


class FakeBapi:
    def __init__(self, payloads: list[Any]):
        self.payloads = list(payloads)
        self.calls = 0

    async def fetch_alpha_list(self):
        self.calls += 1
        val = self.payloads.pop(0)
        if isinstance(val, Exception):
            raise val
        return val

    async def fetch_spot_products(self):
        self.calls += 1
        val = self.payloads.pop(0)
        if isinstance(val, Exception):
            raise val
        return val


@pytest.mark.asyncio
async def test_bapi_error_uses_old_cache_and_keeps_alert_independent():
    now = 10_000_000
    sym = SimpleNamespace(
        symbol="ABCUSDT",
        base_asset="ABC",
        manual_mcap_usd=12_345_678.0,
        market_cap_usd=1.0,
        mcap_source="binance_spot",
        mcap_price_source="spot",
        mcap_stale=False,
        token_source="spot",
        token_ref="spot-abc",
        chain_id="BSC",
        contract_address="0x1",
        circulating_supply=1000.0,
        mcap_updated_at=now - 1000,
        updated_at=now - 1000,
    )
    old_alpha = SimpleNamespace(
        source="alpha_list", fetched_at=now - 1_000_000, ok=True, error=None,
        payload={"data": [{"symbol": "ABC", "chainId": "BSC", "contractAddress": "0x1",
                           "circulatingSupply": 1000, "price": 2.0}]},
        payload_meta={},
    )
    old_spot = SimpleNamespace(
        source="asset_products", fetched_at=now - 1_000_000, ok=True, error=None,
        payload={"data": []},
        payload_meta={},
    )
    cache = {"alpha_list": old_alpha, "asset_products": old_spot}
    session = _FakeTokenSession([sym], cache)
    bapi = FakeBapi([RuntimeError("429"), RuntimeError("timeout")])
    service = TokenInfoService(
        lambda: make_settings(),
        lambda: session,  # type: ignore[arg-type]
        bapi_client=bapi,  # type: ignore[arg-type]
        clock=lambda: now,
    )
    res = await service.refresh(force=True, mark_prices={"ABCUSDT": 0.5})
    assert bapi.calls == 2
    assert res["alpha_ok"] is False and res["spot_ok"] is False
    # cache cũ vẫn giữ payload để map, stale flag bật, không crash
    assert old_alpha.payload is not None
    assert sym.mcap_stale is True
    assert sym.market_cap_usd == 12_345_678.0  # manual ưu tiên tuyệt đối
    assert sym.mcap_source == "manual"


def test_scan_plan_limits_and_dry_run_parser():
    plan = plan_scan(["BTCUSDT", "ETHUSDT"], limit=241, adhoc_budget_per_min=300, max_weight_per_run=600)
    assert plan["weight_per_symbol"] == 2
    assert plan["total_weight"] == 4
    assert plan["symbols"] == 2
    with pytest.raises(ValueError):
        plan_scan(["A", "B", "C"], limit=500, adhoc_budget_per_min=300, max_weight_per_run=10)
    assert _parse_symbols(" btcusdt, ETHUSDT ,btcusdt") == ["BTCUSDT", "ETHUSDT"]
    with pytest.raises(ValueError):
        _parse_symbols(" , ")
