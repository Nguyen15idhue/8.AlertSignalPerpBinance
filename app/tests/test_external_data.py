from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from app.binance.ratelimit import RateLimiter
from app.config import ROOT_DIR, Settings
from app.services.external_data import (
    AssetContext,
    CoinMappingContext,
    CoinPaprikaAdapter,
    DexScreenerAdapter,
    ExternalDataService,
    ExternalHttpClient,
    ExternalProviderError,
    ExternalRateLimiter,
    MappingResult,
    ProviderResult,
    SnapshotRecord,
    compute_venue_shares,
    map_coinpaprika_asset,
    map_dexscreener_asset,
    normalize_coinpaprika_markets,
    normalize_dexscreener_pairs,
)

ENV_EXAMPLE = ROOT_DIR / ".env.example"
NOW = 1_800_000_000_000


def make_settings(**overrides):
    base = {"telegram_chat_id": "chat-test"}
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


def test_map_coinpaprika_normalized_base_ambiguous_unmatched():
    coins = [
        {"id": "pepe", "symbol": "PEPE", "name": "Pepe"},
        {"id": "btc", "symbol": "BTC", "name": "Bitcoin"},
        {"id": "abc1", "symbol": "ABC", "name": "ABC One"},
        {"id": "abc2", "symbol": "ABC", "name": "ABC Two"},
    ]
    m = map_coinpaprika_asset(coins, "1000PEPE", normalized_base="PEPE")
    assert m.match_status == "matched" and m.external_id == "pepe"
    amb = map_coinpaprika_asset(coins, "ABC")
    assert amb.match_status == "ambiguous" and amb.external_id is None
    un = map_coinpaprika_asset(coins, "NONE")
    assert un.match_status == "unmatched" and un.external_id is None
    assert map_coinpaprika_asset([], "") .match_status == "unmatched"


def test_map_dexscreener_requires_chain_and_contract():
    ok = map_dexscreener_asset(
        AssetContext("COLLECT", "COLLECT", "bsc", "0xAbC123")
    )
    assert ok.match_status == "matched"
    assert ok.chain_id == "bsc" and ok.contract_address == "0xAbC123"
    assert map_dexscreener_asset(
        AssetContext("COLLECT", "COLLECT", None, "0xAbC123")
    ).match_status == "unmatched"
    assert map_dexscreener_asset(
        AssetContext("COLLECT", "COLLECT", "bsc", "0x0000")
    ).match_status == "unmatched"
    assert map_dexscreener_asset(
        AssetContext("COLLECT", "COLLECT", "bsc", None)
    ).match_status == "unmatched"


def test_normalize_coinpaprika_markets_groups_shares_and_missing():
    markets = [
        {"exchange_name": "Binance", "pair": "ABC/USDT", "volume_24h": 600.0, "price": 0.5, "quote_currency_id": "usd"},
        {"exchange_name": "Binance", "pair": "ABC/USD", "volume_24h": 200.0, "price": 0.51, "quote_currency_id": "usd"},
        {"exchange_name": "MEXC", "pair": "ABC/USDT", "volume_24h": 200.0, "price": 0.49, "quote_currency_id": "usd"},
        {"exchange_name": "Other", "pair": "ABC/BTC", "volume_24h": 9999.0, "price": 0.4, "quote_currency_id": "btc"},
    ]
    res = normalize_coinpaprika_markets(markets, fetched_at=NOW)
    assert res.provider == "coinpaprika" and res.fetched_at == NOW
    assert res.summary["total_volume_24h_usd"] == pytest.approx(1000.0)
    assert res.summary["venues_count"] == 2
    venues = {v["venue"]: v for v in res.venues}
    assert venues["Binance"]["volume_24h_usd"] == pytest.approx(800.0)
    assert venues["Binance"]["volume_share_pct"] == pytest.approx(80.0)
    assert venues["Binance"]["pair_count"] == 2
    assert venues["MEXC"]["volume_share_pct"] == pytest.approx(20.0)
    assert res.missing_data == []
    empty = normalize_coinpaprika_markets([], fetched_at=NOW)
    assert "coinpaprika_no_markets" in empty.missing_data
    assert empty.venues == []


def test_normalize_dexscreener_pairs_filters_contract_and_aggregates():
    ctx = AssetContext("COLLECT", "COLLECT", "bsc", "0xabc")
    pairs = [
        {
            "chainId": "bsc", "dexId": "pancakeswap", "pairAddress": "0xpair1",
            "baseToken": {"address": "0xABC", "symbol": "COLLECT"},
            "quoteToken": {"symbol": "WBNB"},
            "priceUsd": "0.03", "liquidity": {"usd": 120000}, "volume": {"h1": 10, "h6": 50, "h24": 200},
            "fdv": 5000000, "marketCap": 3000000,
        },
        {
            "chainId": "bsc", "dexId": "uniswap", "pairAddress": "0xpair2",
            "baseToken": {"address": "0xabc", "symbol": "COLLECT"},
            "quoteToken": {"symbol": "USDT"},
            "priceUsd": "0.031", "liquidity": {"usd": 80000}, "volume": {"h24": 100},
        },
        {
            "chainId": "bsc", "dexId": "bad", "pairAddress": "0xother",
            "baseToken": {"address": "0xdead", "symbol": "FAKE"},
            "liquidity": {"usd": 999999}, "volume": {"h24": 999999},
        },
        {
            "chainId": "eth", "dexId": "uni", "pairAddress": "0xchain",
            "baseToken": {"address": "0xabc", "symbol": "COLLECT"},
            "liquidity": {"usd": 999}, "volume": {"h24": 1},
        },
    ]
    res = normalize_dexscreener_pairs(pairs, context=ctx, fetched_at=NOW)
    assert res.summary["dex_pool_count"] == 2
    assert res.summary["dex_liquidity_usd"] == pytest.approx(200000.0)
    assert res.summary["dex_volume_24h_usd"] == pytest.approx(300.0)
    assert res.dex_pools[0]["pair_address"] == "0xpair1"
    assert res.dex_pools[0]["liquidity_usd"] == pytest.approx(120000.0)
    assert res.missing_data == []
    empty = normalize_dexscreener_pairs([], context=ctx, fetched_at=NOW)
    assert "dexscreener_no_pools" in empty.missing_data


@pytest.mark.asyncio
async def test_external_limiter_separate_and_slides_window():
    settings = make_settings(external_max_requests_per_min=2)
    clock = [0]
    sleeps: list[float] = []

    async def fake_sleep(sec):
        sleeps.append(sec)
        clock[0] += int(sec * 1000)

    limiter = ExternalRateLimiter(lambda: settings, clock=lambda: clock[0], sleep=fake_sleep)
    await limiter.acquire()
    await limiter.acquire()
    assert sleeps == []
    await limiter.acquire()  # vượt 2/phút → phải chờ hết cửa sổ 60s
    assert sleeps and sleeps[0] == pytest.approx(60.0)
    assert limiter.total_acquired == 3
    # Không đụng limiter fapi
    fapi = RateLimiter(lambda: settings, clock=lambda: 0.0)
    assert fapi.snapshot()["used"]["total"] == 0


@pytest.mark.asyncio
async def test_external_http_429_retry_after_and_timeout():
    settings = make_settings(external_timeout_sec=1)
    limiter = ExternalRateLimiter(lambda: settings, clock=lambda: 0)
    sleeps: list[float] = []

    async def fake_sleep(sec):
        sleeps.append(sec)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json={"ok": True})

    client = ExternalHttpClient(
        lambda: settings, limiter, transport=httpx.MockTransport(handler), sleep=fake_sleep
    )
    data = await client.get_json("https://api.test/x")
    assert data == {"ok": True} and calls["n"] == 2
    assert sleeps and sleeps[0] == pytest.approx(2.0)

    def fail_handler(request):
        return httpx.Response(500)

    c2 = ExternalHttpClient(
        lambda: settings, limiter, transport=httpx.MockTransport(fail_handler), sleep=fake_sleep
    )
    with pytest.raises(ExternalProviderError) as exc_info:
        await c2.get_json("https://api.test/x")
    assert exc_info.value.status_code == 500


class FakeRepo:
    def __init__(self, context: CoinMappingContext | None = None):
        self.context = context or CoinMappingContext("COLLECT", "COLLECT", "bsc", "0xabc")
        self.asset_map: dict[tuple[str, str], MappingResult] = {}
        self.snapshots: list[SnapshotRecord] = []
        self.saved_maps: list[tuple] = []

    async def get_coin_mapping_context(self, base_asset):
        return self.context

    async def get_asset_map(self, base_asset, provider):
        return self.asset_map.get((base_asset, provider))

    async def save_asset_map(self, base_asset, provider, mapping, updated_at):
        self.asset_map[(base_asset, provider)] = mapping
        self.saved_maps.append((base_asset, provider, mapping, updated_at))

    async def latest_snapshot_by_base(self, base_asset, provider):
        rows = [
            s for s in self.snapshots if s.base_asset == base_asset and s.provider == provider
        ]
        if not rows:
            return None
        return max(rows, key=lambda s: (s.fetched_at, s.signal_id))

    async def save_snapshot(self, snapshot):
        # Unique (signal_id, provider): thay thế nếu đã có
        self.snapshots = [
            s for s in self.snapshots
            if not (s.signal_id == snapshot.signal_id and s.provider == snapshot.provider)
        ]
        self.snapshots.append(snapshot)


class FakeProviderAdapter:
    def __init__(self, provider, result=None, mapping=None, fail=False):
        self.provider = provider
        self.result = result
        self.mapping = mapping or MappingResult("matched", external_id="x", provider_symbol="X")
        self.fail = fail
        self.resolve_calls = 0
        self.fetch_calls = 0

    async def resolve(self, context):
        self.resolve_calls += 1
        return self.mapping

    async def fetch(self, arg, *, fetched_at=None):
        self.fetch_calls += 1
        if self.fail:
            raise ExternalProviderError("down")
        return self.result or ProviderResult(
            provider=self.provider,
            match_status="matched",
            fetched_at=fetched_at or NOW,
            summary={"provider": self.provider},
            venues=[] if self.provider == "coinpaprika" else None,
            dex_pools=[] if self.provider == "dexscreener" else None,
        )


@pytest.mark.asyncio
async def test_service_disabled_no_requests_and_cache_per_base_asset():
    settings = make_settings(enable_signal_context=True, external_data_enabled=True, external_cache_min=30)
    repo = FakeRepo()
    cp = FakeProviderAdapter("coinpaprika", ProviderResult("coinpaprika", "matched", NOW, {"total_volume_24h_usd": 10}, venues=[{"venue": "Binance", "volume_24h_usd": 10}]))
    ds = FakeProviderAdapter("dexscreener", ProviderResult("dexscreener", "matched", NOW, {"dex_pool_count": 1}, dex_pools=[{"dex": "pancake", "liquidity_usd": 100}]))
    service = ExternalDataService(
        lambda: settings, repo, coinpaprika=cp, dexscreener=ds, clock=lambda: NOW
    )
    # Tắt → không gọi provider
    off = make_settings(enable_signal_context=False)
    svc_off = ExternalDataService(lambda: off, repo, coinpaprika=cp, dexscreener=ds, clock=lambda: NOW)
    assert await svc_off.collect_for_signal(signal_id=1, symbol="COLLECTUSDT", base_asset="COLLECT") == {}
    assert cp.fetch_calls == 0 and ds.fetch_calls == 0

    res1 = await service.collect_for_signal(signal_id=1, symbol="COLLECTUSDT", base_asset="COLLECT")
    assert set(res1.keys()) == {"coinpaprika", "dexscreener"}
    assert cp.fetch_calls == 1 and ds.fetch_calls == 1
    assert service.requests_total == 3  # /v1/coins mapping + 2 fetch
    # Signal 2 cùng base_asset trong cache 30' → không gọi provider lại
    res2 = await service.collect_for_signal(signal_id=2, symbol="COLLECTUSDT", base_asset="COLLECT")
    assert cp.fetch_calls == 1 and ds.fetch_calls == 1
    assert res2["coinpaprika"].summary.get("cached") is True
    assert service.requests_total == 3
    snap2 = [s for s in repo.snapshots if s.signal_id == 2 and s.provider == "coinpaprika"]
    assert len(snap2) == 1 and snap2[0].fetched_at == NOW
    # force=True gọi lại provider
    await service.collect_for_signal(signal_id=3, symbol="COLLECTUSDT", base_asset="COLLECT", force=True)
    assert cp.fetch_calls == 2 and ds.fetch_calls == 2


@pytest.mark.asyncio
async def test_service_stale_cache_on_error_then_missing_and_unmatched():
    settings = make_settings(external_cache_min=30)
    repo = FakeRepo()
    repo.asset_map[("COLLECT", "coinpaprika")] = MappingResult("matched", external_id="collect", provider_symbol="COLLECT")
    good = ProviderResult("coinpaprika", "matched", NOW, {"total_volume_24h_usd": 500}, venues=[{"venue": "Binance", "volume_24h_usd": 500}])
    cp = FakeProviderAdapter("coinpaprika", result=good)
    ds = FakeProviderAdapter("dexscreener", mapping=MappingResult("unmatched", note="missing_chain_or_contract"))
    clock = [NOW]
    service = ExternalDataService(
        lambda: settings, repo, coinpaprika=cp, dexscreener=ds, clock=lambda: clock[0]
    )
    await service.collect_for_signal(signal_id=1, symbol="COLLECTUSDT", base_asset="COLLECT")
    assert cp.fetch_calls == 1
    # sau 31' (stale nhưng <= 60') provider lỗi → dùng cache stale + missing_data
    clock[0] = NOW + 31 * 60_000
    cp.fail = True
    service.requests_total = 0
    service.requests_failed = 0
    res = await service.collect_for_signal(signal_id=2, symbol="COLLECTUSDT", base_asset="COLLECT")
    assert res["coinpaprika"].summary.get("stale") is True
    assert res["coinpaprika"].venues and res["coinpaprika"].venues[0]["venue"] == "Binance"
    assert any("provider_error" in m for m in res["coinpaprika"].missing_data)
    assert service.requests_failed >= 1
    # sau > 60' cache hết hạn → missing_data, không stale venues, không exception
    clock[0] = NOW + 90 * 60_000
    res2 = await service.collect_for_signal(signal_id=3, symbol="COLLECTUSDT", base_asset="COLLECT")
    assert res2["coinpaprika"].venues is None
    assert any("provider_error" in m for m in res2["coinpaprika"].missing_data)
    # mapping unmatched → không fetch, ghi snapshot missing
    assert ds.fetch_calls == 0
    assert res2["dexscreener"].match_status == "unmatched"
    assert any("unmatched" in m for m in res2["dexscreener"].missing_data)
    snap = [s for s in repo.snapshots if s.signal_id == 3 and s.provider == "dexscreener"]
    assert snap and snap[0].match_status == "unmatched"
