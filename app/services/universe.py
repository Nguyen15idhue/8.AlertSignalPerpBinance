"""Universe Binance USDⓈ-M: exchangeInfo, ticker 24h, pool CORE/UNKNOWN_WATCH, hysteresis.

Hàm thuần cho parse/quyết định pool để test tất định; service điều phối DB/gateway.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.binance.rest import BinanceRestClient
from app.config import Settings
from app.models import CollectorState, Symbol

logger = logging.getLogger(__name__)

UNIVERSE_REFRESH_SEC = 60
EXCHANGE_INFO_REFRESH_HOURS = 12


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class SymbolSpec:
    symbol: str
    base_asset: str
    status: str
    price_precision: int | None
    qty_precision: int | None
    onboard_date: int | None


def parse_exchange_info(payload: Mapping[str, Any]) -> list[SymbolSpec]:
    """Lọc perpetual USDT TRADING underlyingType=COIN (loại INDEX như BTCDOM/ALL)."""
    result: list[SymbolSpec] = []
    for raw in payload.get("symbols", []) if isinstance(payload, dict) else []:
        if not isinstance(raw, dict):
            continue
        if raw.get("contractType") != "PERPETUAL":
            continue
        if raw.get("quoteAsset") != "USDT" or raw.get("marginAsset") != "USDT":
            continue
        if raw.get("status") != "TRADING":
            continue
        if raw.get("underlyingType") != "COIN":
            continue
        symbol = str(raw.get("symbol") or "").upper()
        base = str(raw.get("baseAsset") or "").upper()
        if not symbol or not base:
            continue
        filters = raw.get("filters") or []
        price_prec = raw.get("pricePrecision")
        qty_prec = raw.get("quantityPrecision")
        # Nếu thiếu precision cấp symbol, đọc từ filter PRICE_FILTER/LOT_SIZE.
        if price_prec is None or qty_prec is None:
            for flt in filters:
                if not isinstance(flt, dict):
                    continue
                if flt.get("filterType") == "PRICE_FILTER" and price_prec is None:
                    tick = flt.get("tickSize")
                    if tick:
                        price_prec = _precision_from_step(str(tick))
                if flt.get("filterType") == "LOT_SIZE" and qty_prec is None:
                    step = flt.get("stepSize")
                    if step:
                        qty_prec = _precision_from_step(str(step))
        result.append(
            SymbolSpec(
                symbol=symbol,
                base_asset=base,
                status="TRADING",
                price_precision=int(price_prec) if price_prec is not None else None,
                qty_precision=int(qty_prec) if qty_prec is not None else None,
                onboard_date=int(raw["onboardDate"])
                if raw.get("onboardDate") is not None
                else None,
            )
        )
    return result


def _precision_from_step(step: str) -> int | None:
    try:
        value = float(step)
    except ValueError:
        return None
    if value <= 0:
        return None
    text = f"{value:.12f}".rstrip("0").rstrip(".")
    if "." not in text:
        return 0
    return len(text.split(".", 1)[1])


def parse_ticker_24h(payload: Any) -> dict[str, dict[str, float | None]]:
    """Chuẩn hóa ticker all-market → {symbol: {qv24_usd, last_price, price_change_24h_pct}}."""
    if not isinstance(payload, list):
        return {}
    result: dict[str, dict[str, float | None]] = {}
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        symbol = str(raw.get("symbol") or "").upper()
        if not symbol:
            continue
        result[symbol] = {
            "qv24_usd": _to_float(raw.get("quoteVolume")),
            "last_price": _to_float(raw.get("lastPrice")),
            "price_change_24h_pct": _to_float(raw.get("priceChangePercent")),
        }
    return result


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


@dataclass(slots=True)
class UniverseDecision:
    in_universe: bool
    universe_reason: str
    hysteresis_count: int
    mcap_source: str | None = None
    market_cap_usd: float | None = None


def evaluate_universe_symbol(
    *,
    market_cap_usd: float | None,
    qv24_usd: float | None,
    mcap_min_usd: float,
    mcap_max_usd: float,
    min_qv24_usd: float,
    prev_in_universe: bool,
    prev_reason: str | None,
    prev_hysteresis_count: int,
    mcap_hysteresis_pct: float = 20.0,
    mcap_stale: bool = False,
    use_oi_proxy: bool = False,
    oi_notional_usd: float | None = None,
    oi_min_usd: float = 300_000,
    oi_max_usd: float = 30_000_000,
) -> UniverseDecision:
    """Quyết định pool CORE/UNKNOWN_WATCH + hysteresis 2 vòng (±20%)."""
    qv_ok = min_qv24_usd <= 0 or (
        qv24_usd is not None and qv24_usd >= min_qv24_usd
    )
    mcap_known = market_cap_usd is not None and market_cap_usd > 0
    was_core = prev_in_universe and (prev_reason == "core" or prev_reason is None)

    if was_core:
        if not mcap_known:
            if mcap_stale:
                # API lỗi tạm thời: giữ cache cũ, không loại ngay
                return UniverseDecision(
                    True, "core", max(0, prev_hysteresis_count), "binance_spot", None
                )
            # Không còn mcap (chưa từng có) → xem xét như coin mới/unknown bên dưới.
        else:
            factor = max(0.0, float(mcap_hysteresis_pct)) / 100.0
            low = mcap_min_usd * max(0.0, 1.0 - factor)
            high = mcap_max_usd * (1.0 + factor)
            mcap_violation = market_cap_usd < low or market_cap_usd > high
            qv_violation = min_qv24_usd > 0 and (
                qv24_usd is None or qv24_usd < 0.8 * min_qv24_usd
            )
            if mcap_violation or qv_violation:
                new_count = max(0, prev_hysteresis_count) + 1
                if new_count >= 2:
                    return UniverseDecision(False, "out_of_range", 0, "unknown", None)
                return UniverseDecision(True, "core", new_count, None, market_cap_usd)
            return UniverseDecision(True, "core", 0, None, market_cap_usd)

    # Coin mới / không còn core: phải đạt ngưỡng chuẩn CORE nghiêm ngặt.
    if (
        mcap_known
        and mcap_min_usd <= market_cap_usd <= mcap_max_usd
        and qv_ok
    ):
        return UniverseDecision(
            True, "core", 0, None, market_cap_usd
        )

    # UNKNOWN_WATCH chỉ khi bật proxy và OI notional + qv24 đạt.
    if (
        use_oi_proxy
        and mcap_known is False
        and oi_notional_usd is not None
        and oi_min_usd <= oi_notional_usd <= oi_max_usd
        and qv_ok
    ):
        return UniverseDecision(True, "unknown_watch", 0, "oi_proxy", None)

    reason = "out_of_range" if mcap_known else "unknown"
    return UniverseDecision(False, reason, 0, "unknown", None)


class UniverseService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        session_factory: async_sessionmaker[AsyncSession],
        gateway: BinanceRestClient,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._session_factory = session_factory
        self._gateway = gateway
        self._clock = clock or now_ms
        self._oi_cache: dict[str, tuple[int, float | None]] = {}

    async def refresh_exchange_info(self) -> dict[str, Any]:
        payload = await self._gateway.get_exchange_info()
        specs = parse_exchange_info(payload)
        if not specs:
            # Payload rỗng/lạ: KHÔNG đánh dấu toàn bộ universe INACTIVE.
            logger.warning(
                "exchangeInfo rỗng/lạ; giữ nguyên universe hiện tại",
                extra={"job": "universe", "context": {"specs": 0}},
            )
            return {"total": 0, "skipped": True, "symbols": []}
        now = self._clock()
        async with self._session_factory() as session:
            existing = {
                row.symbol: row
                for row in (await session.execute(select(Symbol))).scalars().all()
            }
            seen: set[str] = set()
            for spec in specs:
                seen.add(spec.symbol)
                row = existing.get(spec.symbol)
                if row is None:
                    row = Symbol(
                        symbol=spec.symbol,
                        base_asset=spec.base_asset,
                        status=spec.status,
                        updated_at=now,
                    )
                    session.add(row)
                else:
                    row.base_asset = spec.base_asset
                    row.status = spec.status
                    row.updated_at = now
                row.price_precision = spec.price_precision
                row.qty_precision = spec.qty_precision
                row.onboard_date = spec.onboard_date
            for symbol, row in existing.items():
                if symbol not in seen:
                    row.status = "INACTIVE"
                    row.in_universe = False
                    row.universe_reason = "not_listed"
                    row.updated_at = now
            await session.commit()
        return {"total": len(specs), "symbols": [s.symbol for s in specs]}

    async def refresh_ticker(self) -> dict[str, Any]:
        payload = await self._gateway.get_ticker_24h()
        tickers = parse_ticker_24h(payload)
        now = self._clock()
        updated = 0
        async with self._session_factory() as session:
            rows = (await session.execute(select(Symbol))).scalars().all()
            for row in rows:
                tick = tickers.get(row.symbol)
                if not tick:
                    continue
                row.qv24_usd = tick["qv24_usd"]
                row.last_price = tick["last_price"]
                row.price_change_24h_pct = tick["price_change_24h_pct"]
                row.updated_at = now
                updated += 1
            await session.commit()
        return {"updated": updated}

    async def evaluate_universe(
        self,
        *,
        mark_prices: Mapping[str, float | None] | None = None,
    ) -> dict[str, list[str]]:
        settings = self._settings_provider()
        now = self._clock()
        mark_prices = mark_prices or {}
        entered: list[str] = []
        exited: list[str] = []
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Symbol).where(Symbol.status == "TRADING")
                )
            ).scalars().all()
            # OI proxy (mặc định tắt): chỉ gọi fapi cho symbol không có mcap,
            # cache 5 phút + giới hạn 20 request/round để không ăn hết budget prod.
            oi_cache: dict[str, float | None] = {}
            if settings.use_oi_proxy_for_unknown:
                probes = 0
                for row in rows:
                    if row.market_cap_usd is not None or row.qv24_usd is None:
                        continue
                    cached = self._oi_cache.get(row.symbol)
                    if cached is not None and now - cached[0] < 5 * 60_000:
                        oi_cache[row.symbol] = cached[1]
                        continue
                    if probes >= 20:
                        continue
                    mark = mark_prices.get(row.symbol) or row.last_price
                    if mark is None or mark <= 0:
                        oi_cache[row.symbol] = None
                        continue
                    probes += 1
                    try:
                        data = await self._gateway.get_open_interest(
                            row.symbol, timeout=0.2
                        )
                        oi = _to_float(data.get("openInterest"))
                        notional = oi * mark if oi is not None else None
                        self._oi_cache[row.symbol] = (now, notional)
                        oi_cache[row.symbol] = notional
                    except Exception as exc:
                        self._oi_cache[row.symbol] = (now, None)
                        logger.warning(
                            "Open interest proxy failed",
                            extra={
                                "job": "universe",
                                "context": {
                                    "symbol": row.symbol,
                                    "error": type(exc).__name__,
                                },
                            },
                        )
                        oi_cache[row.symbol] = None
            for row in rows:
                decision = evaluate_universe_symbol(
                    market_cap_usd=row.market_cap_usd,
                    qv24_usd=row.qv24_usd,
                    mcap_min_usd=settings.mcap_min_usd,
                    mcap_max_usd=settings.mcap_max_usd,
                    min_qv24_usd=settings.min_qv24_usd,
                    prev_in_universe=bool(row.in_universe),
                    prev_reason=row.universe_reason,
                    prev_hysteresis_count=int(row.hysteresis_count or 0),
                    mcap_hysteresis_pct=settings.mcap_hysteresis_pct,
                    mcap_stale=bool(row.mcap_stale),
                    use_oi_proxy=settings.use_oi_proxy_for_unknown,
                    oi_notional_usd=oi_cache.get(row.symbol),
                    oi_min_usd=settings.oi_proxy_min_usd,
                    oi_max_usd=settings.oi_proxy_max_usd,
                )
                was_in = bool(row.in_universe)
                row.in_universe = decision.in_universe
                row.universe_reason = decision.universe_reason
                row.hysteresis_count = decision.hysteresis_count
                if decision.mcap_source == "oi_proxy":
                    row.mcap_source = "oi_proxy"
                    row.market_cap_usd = None
                if decision.in_universe and not was_in:
                    entered.append(row.symbol)
                    cs = await session.get(CollectorState, row.symbol)
                    if cs is None:
                        session.add(
                            CollectorState(
                                symbol=row.symbol,
                                tier="COLD",
                                backfill_done=False,
                            )
                        )
                    else:
                        cs.backfill_done = False
                        cs.tier = "COLD"
                elif not decision.in_universe and was_in:
                    exited.append(row.symbol)
                row.updated_at = now
            await session.commit()
        if entered or exited:
            logger.info(
                "Universe membership changed",
                extra={
                    "job": "universe",
                    "context": {"entered": entered, "exited": exited},
                },
            )
        return {"entered": entered, "exited": exited}
