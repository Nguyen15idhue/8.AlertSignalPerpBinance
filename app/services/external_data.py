"""Enrichment đa sàn sau tín hiệu (P6): adapter CoinPaprika/DexScreener + cache/limiter.

- Chỉ phục vụ job signal_context cho signal (không quét universe, không ảnh hưởng alert).
- Limiter riêng theo phút (`EXTERNAL_MAX_REQUESTS_PER_MIN`), không đụng ngân sách fapi.
- Mapping ưu tiên contract/chain (Dex) và symbol normalized từ coin_mapping (CoinPaprika);
  ambiguous/unmatched → KHÔNG lấy số, ghi missing_data.
- Cache theo base_asset/provider (EXTERNAL_CACHE_MIN); provider lỗi → cache stale nếu còn
  trong cửa sổ 2*cache_min, hết hạn → missing_data; không throw chết task.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

COINPAPRIKA_BASE = "https://api.coinpaprika.com"
DEXSCREENER_BASE = "https://api.dexscreener.com"
PROVIDER_COINPAPRIKA = "coinpaprika"
PROVIDER_DEXSCREENER = "dexscreener"
PROVIDER_AGGREGATE = "aggregate"
MINUTE_MS = 60_000
EXTERNAL_EVENT_WINDOW_MS = MINUTE_MS


def now_ms() -> int:
    return int(time.time() * 1000)


class ExternalProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_s = retry_after_s


def parse_retry_after_s(value: str | None) -> int | None:
    if not value:
        return None
    try:
        v = int(float(value.strip()))
        return v if v >= 1 else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Pure mapping & normalization
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class AssetContext:
    base_asset: str
    normalized_base: str | None = None
    chain_id: str | None = None
    contract_address: str | None = None


@dataclass(slots=True)
class MappingResult:
    match_status: str  # matched | ambiguous | unmatched
    external_id: str | None = None
    provider_symbol: str | None = None
    chain_id: str | None = None
    contract_address: str | None = None
    confidence: float | None = None
    note: str | None = None


@dataclass(slots=True)
class ProviderResult:
    provider: str
    match_status: str
    fetched_at: int
    summary: dict[str, Any] = field(default_factory=dict)
    venues: list[dict[str, Any]] | None = None
    dex_pools: list[dict[str, Any]] | None = None
    missing_data: list[str] = field(default_factory=list)
    raw: dict[str, Any] | None = None


def map_coinpaprika_asset(
    coins: Sequence[Mapping[str, Any]],
    base_asset: str,
    *,
    normalized_base: str | None = None,
) -> MappingResult:
    target = (normalized_base or base_asset or "").strip().upper()
    if not target:
        return MappingResult("unmatched", note="empty_symbol")
    matches = [
        c
        for c in coins
        if isinstance(c, Mapping)
        and str(c.get("symbol") or "").strip().upper() == target
        and str(c.get("id") or "").strip()
    ]
    if not matches:
        return MappingResult("unmatched", note="no_coin_symbol_match")
    if len(matches) > 1:
        # Thử ưu tiên coin active/rank thấp? Không đoán bừa: nhiều ứng viên -> ambiguous.
        return MappingResult(
            "ambiguous",
            note=f"multiple_candidates:{len(matches)}",
            confidence=0.0,
        )
    chosen = matches[0]
    return MappingResult(
        "matched",
        external_id=str(chosen["id"]),
        provider_symbol=str(chosen.get("symbol") or target),
        confidence=0.9,
    )


def map_dexscreener_asset(context: AssetContext) -> MappingResult:
    chain = (context.chain_id or "").strip()
    contract = (context.contract_address or "").strip()
    if not chain or not contract:
        return MappingResult("unmatched", note="missing_chain_or_contract")
    lowered = contract.lower()
    if (
        not contract
        or lowered in ("0x", "null", "none")
        or (lowered.startswith("0x") and set(lowered[2:]) <= {"0"})
        or set(lowered) <= {"0"}
    ):
        return MappingResult("unmatched", note="invalid_contract")
    return MappingResult(
        "matched",
        external_id=contract,
        provider_symbol=context.normalized_base or context.base_asset,
        chain_id=chain,
        contract_address=contract,
        confidence=1.0,
    )


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _venue_type(name: str) -> str:
    lowered = name.lower()
    dex_markers = ("dex", "swap", "pancake", "uniswap", "sushi", "curve", "balancer")
    return "dex" if any(m in lowered for m in dex_markers) else "cex"


def compute_venue_shares(venues: Sequence[dict[str, Any]]) -> tuple[list[dict[str, Any]], float]:
    total = sum(float(v.get("volume_24h_usd") or 0.0) for v in venues)
    out: list[dict[str, Any]] = []
    for v in venues:
        vol = float(v.get("volume_24h_usd") or 0.0)
        row = dict(v)
        row["volume_share_pct"] = (vol / total * 100.0) if total > 0 else 0.0
        out.append(row)
    out.sort(key=lambda r: float(r.get("volume_24h_usd") or 0.0), reverse=True)
    return out, total


def normalize_coinpaprika_markets(
    markets: Sequence[Mapping[str, Any]], *, fetched_at: int
) -> ProviderResult:
    grouped: dict[str, dict[str, Any]] = {}
    market_count = 0
    for m in markets:
        if not isinstance(m, Mapping):
            continue
        exchange_name = str(
            m.get("exchange_name") or m.get("exchange_id") or ""
        ).strip()
        if not exchange_name:
            continue
        vol = _to_float(m.get("volume_24h")) or 0.0
        price = _to_float(m.get("price"))
        pair = str(m.get("pair") or "").strip()
        quote_id = str(m.get("quote_currency_id") or "").lower()
        if quote_id and quote_id not in ("usd", "usdt", "usd coin", "tether"):
            # volume_24h của cặp không quy USD → bỏ khỏi tổng USD để tránh sai đơn vị
            continue
        if vol <= 0 and price is None:
            continue
        market_count += 1
        venue = grouped.get(exchange_name)
        if venue is None:
            grouped[exchange_name] = {
                "venue": exchange_name,
                "venue_type": _venue_type(exchange_name),
                "pair": pair,
                "pair_count": 1,
                "volume_24h_usd": vol,
                "price_usd": price,
                "trust_score": m.get("trust_score"),
                "source": PROVIDER_COINPAPRIKA,
            }
        else:
            venue["volume_24h_usd"] += vol
            venue["pair_count"] += 1
            if price is not None:
                venue["price_usd"] = price
    venues = list(grouped.values())
    venues, total = compute_venue_shares(venues)
    prices = [float(v["price_usd"]) for v in venues if v.get("price_usd") is not None]
    median_price = None
    if prices:
        ordered = sorted(prices)
        mid = len(ordered) // 2
        median_price = (
            ordered[mid]
            if len(ordered) % 2
            else (ordered[mid - 1] + ordered[mid]) / 2.0
        )
    missing: list[str] = []
    if not venues:
        missing.append("coinpaprika_no_markets")
    summary = {
        "provider": PROVIDER_COINPAPRIKA,
        "markets_count": market_count,
        "venues_count": len(venues),
        "total_volume_24h_usd": total,
        "median_price_usd": median_price,
        "source": PROVIDER_COINPAPRIKA,
    }
    raw = {"markets_count": market_count}
    return ProviderResult(
        provider=PROVIDER_COINPAPRIKA,
        match_status="matched",
        fetched_at=fetched_at,
        summary=summary,
        venues=venues,
        missing_data=missing,
        raw=raw,
    )


def normalize_dexscreener_pairs(
    pairs: Sequence[Mapping[str, Any]],
    *,
    context: AssetContext,
    fetched_at: int,
) -> ProviderResult:
    contract = (context.contract_address or "").strip().lower()
    chain = (context.chain_id or "").strip().lower()
    pools: list[dict[str, Any]] = []
    for p in pairs:
        if not isinstance(p, Mapping):
            continue
        base = p.get("baseToken") if isinstance(p.get("baseToken"), Mapping) else {}
        base_addr = str(base.get("address") or "").strip().lower()
        pair_chain = str(p.get("chainId") or "").strip().lower()
        if contract and base_addr != contract:
            continue
        if chain and pair_chain and pair_chain != chain:
            continue
        liquidity = p.get("liquidity") if isinstance(p.get("liquidity"), Mapping) else {}
        volume = p.get("volume") if isinstance(p.get("volume"), Mapping) else {}
        liq_usd = _to_float(liquidity.get("usd")) or 0.0
        pool = {
            "dex": str(p.get("dexId") or ""),
            "pair_address": str(p.get("pairAddress") or ""),
            "pair": f"{base.get('symbol') or ''}/{((p.get('quoteToken') or {}).get('symbol') if isinstance(p.get('quoteToken'), Mapping) else '')}",
            "base_symbol": str(base.get("symbol") or ""),
            "quote_symbol": str((p.get("quoteToken") or {}).get("symbol") or "") if isinstance(p.get("quoteToken"), Mapping) else "",
            "chain_id": str(p.get("chainId") or ""),
            "liquidity_usd": liq_usd,
            "volume_1h_usd": _to_float(volume.get("h1")) or 0.0,
            "volume_6h_usd": _to_float(volume.get("h6")) or 0.0,
            "volume_24h_usd": _to_float(volume.get("h24")) or 0.0,
            "price_usd": _to_float(p.get("priceUsd")),
            "fdv_usd": _to_float(p.get("fdv")),
            "market_cap_usd": _to_float(p.get("marketCap")),
            "source": PROVIDER_DEXSCREENER,
        }
        if not pool["dex"] or liq_usd <= 0 and pool["volume_24h_usd"] <= 0:
            continue
        pools.append(pool)
    pools.sort(key=lambda r: (r["liquidity_usd"], r["volume_24h_usd"]), reverse=True)
    dex_liquidity = sum(p["liquidity_usd"] for p in pools)
    dex_volume = sum(p["volume_24h_usd"] for p in pools)
    prices = [p["price_usd"] for p in pools if p["price_usd"] is not None]
    median_price = None
    if prices:
        ordered = sorted(prices)
        mid = len(ordered) // 2
        median_price = (
            ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0
        )
    missing: list[str] = []
    if not pools:
        missing.append("dexscreener_no_pools")
    summary = {
        "provider": PROVIDER_DEXSCREENER,
        "dex_pool_count": len(pools),
        "dex_liquidity_usd": dex_liquidity,
        "dex_volume_24h_usd": dex_volume,
        "primary_pool": pools[0] if pools else None,
        "median_price_usd": median_price,
        "source": PROVIDER_DEXSCREENER,
    }
    return ProviderResult(
        provider=PROVIDER_DEXSCREENER,
        match_status="matched",
        fetched_at=fetched_at,
        summary=summary,
        dex_pools=pools,
        missing_data=missing,
        raw={"pairs_count": len(pairs)},
    )


# ---------------------------------------------------------------------------
# Limiter & HTTP client riêng cho provider external (không đụng fapi)
# ---------------------------------------------------------------------------
class ExternalRateLimiter:
    """Cửa sổ trượt 60s theo số request/phút; tách hẳn RateLimiter fapi."""

    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        *,
        clock: Callable[[], int] | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._clock = clock or now_ms
        self._sleep = sleep or asyncio.sleep
        self._events: deque[int] = deque()
        self._lock = asyncio.Lock()
        self.total_acquired = 0

    async def acquire(self) -> None:
        async with self._lock:
            limit = max(1, self._settings_provider().external_max_requests_per_min)
            while True:
                now = self._clock()
                while self._events and now - self._events[0] >= EXTERNAL_EVENT_WINDOW_MS:
                    self._events.popleft()
                if len(self._events) < limit:
                    self._events.append(now)
                    self.total_acquired += 1
                    return
                wait_ms = self._events[0] + EXTERNAL_EVENT_WINDOW_MS - now
                await self._sleep(max(0.05, wait_ms / 1000.0))


class ExternalHttpClient:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        limiter: ExternalRateLimiter,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], int] | None = None,
        sleep: Callable[[float], Any] | None = None,
        max_retries: int = 1,
    ) -> None:
        self._settings_provider = settings_provider
        self._limiter = limiter
        self._transport = transport
        self._clock = clock or now_ms
        self._sleep = sleep or asyncio.sleep
        self._max_retries = max_retries

    async def get_json(
        self, url: str, *, params: Mapping[str, Any] | None = None
    ) -> Any:
        settings = self._settings_provider()
        timeout = float(settings.external_timeout_sec)
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            await self._limiter.acquire()
            kwargs: dict[str, Any] = {
                "timeout": httpx.Timeout(timeout, connect=min(5.0, timeout)),
                "follow_redirects": False,
                "headers": {"User-Agent": "pump-short-radar/1.0"},
            }
            if self._transport is not None:
                kwargs["transport"] = self._transport
            try:
                async with httpx.AsyncClient(**kwargs) as client:
                    res = await client.get(url, params=dict(params or {}))
                if res.status_code == 429:
                    retry_after = parse_retry_after_s(res.headers.get("retry-after"))
                    raise ExternalProviderError(
                        "HTTP 429 rate limited",
                        status_code=429,
                        retry_after_s=retry_after,
                    )
                if res.status_code >= 500 or res.status_code == 408:
                    raise ExternalProviderError(
                        f"HTTP {res.status_code}", status_code=res.status_code
                    )
                if res.status_code >= 400:
                    raise ExternalProviderError(
                        f"HTTP {res.status_code}", status_code=res.status_code
                    )
                try:
                    return res.json()
                except ValueError as exc:
                    raise ExternalProviderError("invalid JSON") from exc
            except ExternalProviderError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    if exc.status_code == 429 and exc.retry_after_s:
                        delay = min(float(exc.retry_after_s), 5.0)
                    else:
                        delay = 0.5 * (attempt + 1)
                    await self._sleep(delay)
                    continue
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await self._sleep(0.5 * (attempt + 1))
                    continue
                raise ExternalProviderError(
                    f"{type(exc).__name__}: {str(exc)[:120]}"
                ) from exc
        raise ExternalProviderError(str(last_exc))


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------
class CoinPaprikaAdapter:
    provider = PROVIDER_COINPAPRIKA

    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        http: ExternalHttpClient,
        *,
        base_url: str = COINPAPRIKA_BASE,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._clock = clock or now_ms
        self._coins_cache: list[dict[str, Any]] | None = None

    async def _load_coins(self) -> list[dict[str, Any]]:
        if self._coins_cache is None:
            data = await self._http.get_json(f"{self._base_url}/v1/coins")
            self._coins_cache = data if isinstance(data, list) else []
        return self._coins_cache

    async def resolve(
        self, context: AssetContext
    ) -> MappingResult:
        coins = await self._load_coins()
        return map_coinpaprika_asset(
            coins, context.base_asset, normalized_base=context.normalized_base
        )

    async def fetch(self, coin_id: str, *, fetched_at: int | None = None) -> ProviderResult:
        url = f"{self._base_url}/v1/coins/{quote(coin_id, safe='')}/markets"
        data = await self._http.get_json(url, params={"quotes": "USD"})
        markets = data if isinstance(data, list) else []
        now = fetched_at if fetched_at is not None else self._clock()
        return normalize_coinpaprika_markets(markets, fetched_at=now)


class DexScreenerAdapter:
    provider = PROVIDER_DEXSCREENER

    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        http: ExternalHttpClient,
        *,
        base_url: str = DEXSCREENER_BASE,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._clock = clock or now_ms

    async def resolve(self, context: AssetContext) -> MappingResult:
        return map_dexscreener_asset(context)

    async def fetch(
        self, mapping: MappingResult, *, fetched_at: int | None = None
    ) -> ProviderResult:
        ctx = AssetContext(
            base_asset=mapping.provider_symbol or "",
            normalized_base=mapping.provider_symbol,
            chain_id=mapping.chain_id,
            contract_address=mapping.contract_address,
        )
        chain = quote(str(mapping.chain_id or ""), safe="")
        contract = quote(str(mapping.contract_address or ""), safe="")
        url = f"{self._base_url}/token-pairs/v1/{chain}/{contract}"
        data = await self._http.get_json(url)
        pairs: list[Mapping[str, Any]] = []
        if isinstance(data, list):
            pairs = [p for p in data if isinstance(p, Mapping)]
        elif isinstance(data, Mapping):
            if isinstance(data.get("pairs"), list):
                pairs = [p for p in data["pairs"] if isinstance(p, Mapping)]
            elif isinstance(data.get("pair"), Mapping):
                pairs = [data["pair"]]
        now = fetched_at if fetched_at is not None else self._clock()
        return normalize_dexscreener_pairs(pairs, context=ctx, fetched_at=now)


# ---------------------------------------------------------------------------
# Repository + service (cache theo base_asset, lưu snapshot theo signal/provider)
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class CoinMappingContext:
    base_asset: str
    normalized_base: str | None = None
    chain_id: str | None = None
    contract_address: str | None = None


@dataclass(slots=True)
class SnapshotRecord:
    signal_id: int
    symbol: str
    base_asset: str
    fetched_at: int
    provider: str
    match_status: str
    summary: dict[str, Any] | None = None
    venues: list[dict[str, Any]] | None = None
    dex_pools: list[dict[str, Any]] | None = None
    risk_metrics: dict[str, Any] | None = None
    missing_data: list[str] | None = None
    raw: dict[str, Any] | None = None


class ExternalRepository(Protocol):
    async def get_coin_mapping_context(self, base_asset: str) -> CoinMappingContext: ...

    async def get_asset_map(
        self, base_asset: str, provider: str
    ) -> MappingResult | None: ...

    async def save_asset_map(
        self, base_asset: str, provider: str, mapping: MappingResult, updated_at: int
    ) -> None: ...

    async def latest_snapshot_by_base(
        self, base_asset: str, provider: str
    ) -> SnapshotRecord | None: ...

    async def save_snapshot(self, snapshot: SnapshotRecord) -> None: ...


class ExternalDataService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: ExternalRepository,
        *,
        coinpaprika: CoinPaprikaAdapter | None = None,
        dexscreener: DexScreenerAdapter | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._adapters: dict[str, Any] = {}
        if coinpaprika is not None:
            self._adapters[PROVIDER_COINPAPRIKA] = coinpaprika
        if dexscreener is not None:
            self._adapters[PROVIDER_DEXSCREENER] = dexscreener
        self._clock = clock or now_ms
        self.requests_total = 0
        self.requests_failed = 0
        self.last_error: str | None = None

    def ordered_providers(self, settings: Settings) -> list[str]:
        order = [
            p.strip().lower()
            for p in settings.external_provider_order.split(",")
            if p.strip()
        ]
        return [p for p in order if p in self._adapters]

    async def collect_for_signal(
        self,
        *,
        signal_id: int,
        symbol: str,
        base_asset: str,
        force: bool = False,
    ) -> dict[str, ProviderResult]:
        settings = self._settings_provider()
        results: dict[str, ProviderResult] = {}
        if not settings.enable_signal_context or not settings.external_data_enabled:
            return results
        now = self._clock()
        ctx_raw = await self._repo.get_coin_mapping_context(base_asset)
        context = AssetContext(
            base_asset=base_asset,
            normalized_base=ctx_raw.normalized_base,
            chain_id=ctx_raw.chain_id,
            contract_address=ctx_raw.contract_address,
        )
        fresh_window = settings.external_cache_min * 60_000
        stale_window = fresh_window * 2
        for provider in self.ordered_providers(settings):
            adapter = self._adapters[provider]
            mapping = await self._repo.get_asset_map(base_asset, provider)
            if mapping is None or mapping.match_status != "matched":
                try:
                    mapping = await adapter.resolve(context)
                except ExternalProviderError as exc:
                    self.requests_failed += 1
                    self.last_error = f"{provider}: {exc}"
                    missing = ProviderResult(
                        provider=provider,
                        match_status="unmatched",
                        fetched_at=now,
                        missing_data=[f"provider_error:{type(exc).__name__}"],
                    )
                    await self._repo.save_snapshot(
                        SnapshotRecord(
                            signal_id=signal_id,
                            symbol=symbol,
                            base_asset=base_asset,
                            fetched_at=now,
                            provider=provider,
                            match_status="unmatched",
                            missing_data=missing.missing_data,
                        )
                    )
                    results[provider] = missing
                    continue
                if provider == PROVIDER_COINPAPRIKA:
                    self.requests_total += 1
                await self._repo.save_asset_map(base_asset, provider, mapping, now)
            if mapping.match_status != "matched":
                missing = ProviderResult(
                    provider=provider,
                    match_status=mapping.match_status,
                    fetched_at=now,
                    summary={"note": mapping.note or mapping.match_status},
                    missing_data=[f"{provider}_{mapping.match_status}"],
                )
                await self._repo.save_snapshot(
                    SnapshotRecord(
                        signal_id=signal_id,
                        symbol=symbol,
                        base_asset=base_asset,
                        fetched_at=now,
                        provider=provider,
                        match_status=mapping.match_status,
                        summary=missing.summary,
                        missing_data=missing.missing_data,
                    )
                )
                results[provider] = missing
                continue
            latest = await self._repo.latest_snapshot_by_base(base_asset, provider)
            latest_has_data = bool(
                latest is not None
                and latest.match_status == "matched"
                and (latest.venues or latest.dex_pools)
            )
            if not force and latest is not None:
                age = now - latest.fetched_at
                if age <= fresh_window and latest_has_data:
                    reused = ProviderResult(
                        provider=provider,
                        match_status="matched",
                        fetched_at=latest.fetched_at,
                        summary=dict(latest.summary or {}, cached=True),
                        venues=latest.venues,
                        dex_pools=latest.dex_pools,
                        missing_data=list(latest.missing_data or []),
                        raw=latest.raw,
                    )
                    await self._repo.save_snapshot(
                        SnapshotRecord(
                            signal_id=signal_id,
                            symbol=symbol,
                            base_asset=base_asset,
                            fetched_at=latest.fetched_at,
                            provider=provider,
                            match_status="matched",
                            summary=reused.summary,
                            venues=reused.venues,
                            dex_pools=reused.dex_pools,
                            missing_data=reused.missing_data,
                            raw=reused.raw,
                        )
                    )
                    results[provider] = reused
                    continue
            try:
                self.requests_total += 1
                if provider == PROVIDER_COINPAPRIKA:
                    fresh = await adapter.fetch(str(mapping.external_id), fetched_at=now)
                else:
                    fresh = await adapter.fetch(mapping, fetched_at=now)
                await self._repo.save_snapshot(
                    SnapshotRecord(
                        signal_id=signal_id,
                        symbol=symbol,
                        base_asset=base_asset,
                        fetched_at=fresh.fetched_at,
                        provider=provider,
                        match_status=fresh.match_status,
                        summary=fresh.summary,
                        venues=fresh.venues,
                        dex_pools=fresh.dex_pools,
                        missing_data=fresh.missing_data,
                        raw=fresh.raw,
                    )
                )
                results[provider] = fresh
            except Exception as exc:
                self.requests_failed += 1
                self.last_error = f"{provider}: {type(exc).__name__}"
                logger.warning(
                    "External provider error; dùng cache stale hoặc missing_data",
                    extra={
                        "job": "signal_context",
                        "context": {
                            "provider": provider,
                            "symbol": symbol,
                            "error": type(exc).__name__,
                        },
                    },
                )
                if latest_has_data and latest is not None:
                    age = now - latest.fetched_at
                    if age <= stale_window:
                        stale_result = ProviderResult(
                            provider=provider,
                            match_status="matched",
                            fetched_at=latest.fetched_at,
                            summary=dict(latest.summary or {}, cached=True, stale=True),
                            venues=latest.venues,
                            dex_pools=latest.dex_pools,
                            missing_data=list(latest.missing_data or [])
                            + [f"provider_error:{type(exc).__name__}"],
                            raw=latest.raw,
                        )
                        await self._repo.save_snapshot(
                            SnapshotRecord(
                                signal_id=signal_id,
                                symbol=symbol,
                                base_asset=base_asset,
                                fetched_at=latest.fetched_at,
                                provider=provider,
                                match_status="matched",
                                summary=stale_result.summary,
                                venues=stale_result.venues,
                                dex_pools=stale_result.dex_pools,
                                missing_data=stale_result.missing_data,
                                raw=stale_result.raw,
                            )
                        )
                        results[provider] = stale_result
                        continue
                missing = ProviderResult(
                    provider=provider,
                    match_status="unmatched",
                    fetched_at=now,
                    summary={"cached": False, "stale": False, "error": type(exc).__name__},
                    missing_data=[f"provider_error:{type(exc).__name__}"],
                )
                await self._repo.save_snapshot(
                    SnapshotRecord(
                        signal_id=signal_id,
                        symbol=symbol,
                        base_asset=base_asset,
                        fetched_at=now,
                        provider=provider,
                        match_status="unmatched",
                        summary=missing.summary,
                        missing_data=missing.missing_data,
                    )
                )
                results[provider] = missing
        return results


class SqlExternalRepository:
    """Repository SQL cho external_asset_map/external_snapshot (dùng ở P6-C)."""

    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    async def get_coin_mapping_context(self, base_asset: str) -> CoinMappingContext:
        from sqlalchemy import select

        from app.models import CoinMapping

        async with self._session_factory() as session:
            row = await session.scalar(
                select(CoinMapping).where(CoinMapping.base_asset == base_asset)
            )
            if row is None:
                return CoinMappingContext(base_asset=base_asset)
            return CoinMappingContext(
                base_asset=base_asset,
                normalized_base=row.normalized_base,
                chain_id=row.chain_id,
                contract_address=row.contract_address,
            )

    async def get_asset_map(
        self, base_asset: str, provider: str
    ) -> MappingResult | None:
        from sqlalchemy import select

        from app.models import ExternalAssetMap

        async with self._session_factory() as session:
            row = await session.scalar(
                select(ExternalAssetMap).where(
                    ExternalAssetMap.base_asset == base_asset,
                    ExternalAssetMap.provider == provider,
                )
            )
            if row is None:
                return None
            return MappingResult(
                match_status=str(row.match_status),
                external_id=row.external_id,
                provider_symbol=row.provider_symbol,
                chain_id=row.chain_id,
                contract_address=row.contract_address,
                confidence=row.confidence,
            )

    async def save_asset_map(
        self, base_asset: str, provider: str, mapping: MappingResult, updated_at: int
    ) -> None:
        from sqlalchemy.exc import IntegrityError

        from app.models import ExternalAssetMap

        async with self._session_factory() as session:
            row = await session.get(
                ExternalAssetMap, (base_asset, provider)
            )
            if row is None:
                row = ExternalAssetMap(
                    base_asset=base_asset, provider=provider
                )
                session.add(row)
            row.external_id = mapping.external_id
            row.provider_symbol = mapping.provider_symbol
            row.chain_id = mapping.chain_id
            row.contract_address = mapping.contract_address
            row.match_status = mapping.match_status
            row.confidence = mapping.confidence
            row.updated_at = updated_at
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()

    async def latest_snapshot_by_base(
        self, base_asset: str, provider: str
    ) -> SnapshotRecord | None:
        from sqlalchemy import select

        from app.models import ExternalSnapshot

        async with self._session_factory() as session:
            row = await session.scalar(
                select(ExternalSnapshot)
                .where(
                    ExternalSnapshot.base_asset == base_asset,
                    ExternalSnapshot.provider == provider,
                )
                .order_by(ExternalSnapshot.fetched_at.desc(), ExternalSnapshot.id.desc())
                .limit(1)
            )
            if row is None:
                return None
            return SnapshotRecord(
                signal_id=int(row.signal_id),
                symbol=row.symbol,
                base_asset=row.base_asset,
                fetched_at=int(row.fetched_at),
                provider=row.provider,
                match_status=row.match_status,
                summary=row.summary,
                venues=row.venues,
                dex_pools=row.dex_pools,
                risk_metrics=row.risk_metrics,
                missing_data=row.missing_data,
                raw=row.raw,
            )

    async def save_snapshot(self, snapshot: SnapshotRecord) -> None:
        from sqlalchemy import select
        from sqlalchemy.exc import IntegrityError

        from app.models import ExternalSnapshot

        async with self._session_factory() as session:
            row = await session.scalar(
                select(ExternalSnapshot).where(
                    ExternalSnapshot.signal_id == snapshot.signal_id,
                    ExternalSnapshot.provider == snapshot.provider,
                )
            )
            if row is None:
                row = ExternalSnapshot(
                    signal_id=snapshot.signal_id,
                    provider=snapshot.provider,
                )
                session.add(row)
            row.symbol = snapshot.symbol
            row.base_asset = snapshot.base_asset
            row.fetched_at = snapshot.fetched_at
            row.match_status = snapshot.match_status
            row.summary = snapshot.summary
            row.venues = snapshot.venues
            row.dex_pools = snapshot.dex_pools
            row.risk_metrics = snapshot.risk_metrics
            row.missing_data = snapshot.missing_data
            row.raw = snapshot.raw
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
