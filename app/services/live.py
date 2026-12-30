"""Snapshot JSON cho /api/symbols và /api/live (P1-D + P2-D)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from app.binance.ws import MarkPrice
from app.config import Settings
from app.models import Symbol
from app.services.indicators import compute_indicators


def symbol_to_dict(row: Any) -> dict[str, Any]:
    return {
        "symbol": row.symbol,
        "base_asset": row.base_asset,
        "status": row.status,
        "price_precision": row.price_precision,
        "qty_precision": row.qty_precision,
        "onboard_date": row.onboard_date,
        "token_source": row.token_source,
        "token_ref": row.token_ref,
        "chain_id": row.chain_id,
        "contract_address": row.contract_address,
        "market_cap_usd": row.market_cap_usd,
        "circulating_supply": row.circulating_supply,
        "manual_mcap_usd": row.manual_mcap_usd,
        "mcap_source": row.mcap_source,
        "mcap_price_source": row.mcap_price_source,
        "mcap_stale": bool(row.mcap_stale),
        "mcap_updated_at": row.mcap_updated_at,
        "qv24_usd": row.qv24_usd,
        "price_change_24h_pct": row.price_change_24h_pct,
        "last_price": row.last_price,
        "in_universe": bool(row.in_universe),
        "universe_reason": row.universe_reason,
        "hysteresis_count": row.hysteresis_count,
        "updated_at": row.updated_at,
    }


def build_live_snapshot(
    rows: list[Any],
    live_prices: Mapping[str, MarkPrice] | None = None,
    *,
    tiers: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Snapshot cơ bản P1 (giữ tương thích test P1)."""
    live_prices = live_prices or {}
    tiers = tiers or {}
    items: list[dict[str, Any]] = []
    for row in rows:
        live = live_prices.get(row.symbol)
        mark = live.mark if live is not None else None
        price = mark if mark is not None else row.last_price
        items.append(
            {
                "symbol": row.symbol,
                "price": price,
                "mark": mark,
                "index": live.index if live is not None else None,
                "funding": live.funding_rate if live is not None else None,
                "basis_pct": live.basis_pct if live is not None else None,
                "next_funding": live.next_funding_time_ms if live is not None else None,
                "live_ts": live.ts_ms if live is not None else None,
                "last_price": row.last_price,
                "qv24_usd": row.qv24_usd,
                "price_change_24h_pct": row.price_change_24h_pct,
                "market_cap_usd": row.market_cap_usd,
                "mcap_source": row.mcap_source,
                "mcap_price_source": row.mcap_price_source,
                "in_universe": bool(row.in_universe),
                "universe_reason": row.universe_reason,
                "tier": tiers.get(row.symbol),
                "updated_at": row.updated_at,
            }
        )
    return items


async def load_universe_rows(database: Any) -> list[Any]:
    """Đọc danh sách symbol in_universe từ DB (dùng chung cho /api/live và live loop cache)."""
    session_factory = getattr(database, "session_factory", None)
    if session_factory is None:
        return []
    async with session_factory() as session:
        return list(
            (
                await session.execute(
                    select(Symbol)
                    .where(Symbol.in_universe.is_(True))
                    .order_by(Symbol.symbol)
                )
            ).scalars().all()
        )


def _bars_signature(bars: Any) -> tuple[Any, ...] | None:
    """Chữ ký O(1) của deque nến đã đóng: đổi khi có nến đóng mới/backfill."""
    try:
        if not bars:
            return None
        first = bars[0]
        last = bars[-1]
        return (
            len(bars),
            first.get("open_time"),
            last.get("open_time"),
            last.get("close"),
            last.get("high"),
            last.get("low"),
            last.get("quote_volume"),
            last.get("taker_buy_quote"),
        )
    except Exception:
        return None


def build_live_items(
    rows: list[Any],
    live_prices: Mapping[str, MarkPrice] | None = None,
    *,
    tiers: Mapping[str, str] | None = None,
    bars_by_symbol: Mapping[str, list[dict[str, Any]]] | None = None,
    recent_signals: set[str] | None = None,
    armed_open: set[str] | None = None,
    settings: Settings | None = None,
    indicator_cache: dict[str, tuple[tuple[Any, ...], Any]] | None = None,
) -> list[dict[str, Any]]:
    """Snapshot mở rộng P2-D: metrics chỉ báo + state + cảnh báo.

    `indicator_cache` (tùy chọn) giữ Indicators theo chữ ký nến để live loop
    không tính lại 339 symbol mỗi giây khi nến 1m chưa đổi.
    """
    live_prices = live_prices or {}
    tiers = tiers or {}
    bars_by_symbol = bars_by_symbol or {}
    recent_signals = recent_signals or set()
    armed_open = armed_open or set()
    items: list[dict[str, Any]] = []
    for row in rows:
        live = live_prices.get(row.symbol)
        mark = live.mark if live is not None else None
        price = mark if mark is not None else row.last_price
        funding = live.funding_rate if live is not None else None
        basis_raw = live.basis_pct if live is not None else None
        basis = (
            float(basis_raw) if isinstance(basis_raw, (int, float)) else None
        )
        bars = bars_by_symbol.get(row.symbol) or []
        ind = None
        if bars:
            try:
                if indicator_cache is not None:
                    sig = _bars_signature(bars)
                    cached = indicator_cache.get(row.symbol)
                    if cached is not None and cached[0] == sig and sig is not None:
                        ind = cached[1]
                    else:
                        ind = compute_indicators(bars)
                        if sig is not None:
                            indicator_cache[row.symbol] = (sig, ind)
                else:
                    ind = compute_indicators(bars)
            except Exception:
                ind = None
        warnings: list[str] = []
        funding_neg = False
        if settings is not None:
            if (
                funding is not None
                and funding <= settings.flag_funding_neg / 100.0
            ) or (basis is not None and basis <= settings.flag_basis_neg):
                funding_neg = True
                warnings.append("Cảnh báo funding âm/discount")
        tier = tiers.get(row.symbol) or "COLD"
        base_state = tier
        if row.symbol in armed_open and row.symbol in recent_signals:
            base_state = "PUMP vừa báo · ARMED/OPEN"
        elif row.symbol in armed_open:
            base_state = "ARMED/OPEN"
        elif row.symbol in recent_signals:
            base_state = "PUMP vừa báo"
        elif (
            ind is not None
            and settings is not None
            and ind.leg_duration_min is not None
            and ind.leg_duration_min > settings.sig_max_leg_min
            and ind.chg_5m is not None
            and ind.chg_5m >= 0.02
        ):
            base_state = "DÀI (>120') — không alert"
        state = base_state
        if funding_neg:
            state = f"{base_state} · Cảnh báo funding âm/discount"
        items.append(
            {
                "symbol": row.symbol,
                "price": price,
                "mark": mark,
                "index": live.index if live is not None else None,
                "funding": funding,
                "basis": basis,
                "basis_pct": basis,
                "next_funding": live.next_funding_time_ms if live is not None else None,
                "live_ts": live.ts_ms if live is not None else None,
                "last_price": row.last_price,
                "chg1m": (
                    ind.chg_1m * 100.0
                    if ind is not None and ind.chg_1m is not None
                    else None
                ),
                "chg5m": (
                    ind.chg_5m * 100.0
                    if ind is not None and ind.chg_5m is not None
                    else None
                ),
                "chg15m": (
                    ind.chg_15m * 100.0
                    if ind is not None and ind.chg_15m is not None
                    else None
                ),
                "chg1h": (
                    ind.chg_1h * 100.0
                    if ind is not None and ind.chg_1h is not None
                    else None
                ),
                "qv5m": ind.qv_5m if ind is not None else None,
                "qv24_usd": row.qv24_usd,
                "volRatio5m": ind.vol_ratio_5m if ind is not None else None,
                "takerBuy5m": ind.taker_buy_5m if ind is not None else None,
                "score": ind.score if ind is not None else 0.0,
                "state": state,
                "tier": tier,
                "warnings": warnings,
                "funding_neg": funding_neg,
                "legDurationMin": (
                    ind.leg_duration_min if ind is not None else None
                ),
                "legGainPct": (
                    ind.leg_gain_pct * 100.0
                    if ind is not None and ind.leg_gain_pct is not None
                    else None
                ),
                "market_cap_usd": row.market_cap_usd,
                "mcap": row.market_cap_usd,
                "mcap_source": row.mcap_source,
                "mcap_price_source": row.mcap_price_source,
                "price_change_24h_pct": row.price_change_24h_pct,
                "in_universe": bool(row.in_universe),
                "universe_reason": row.universe_reason,
                "updated_at": row.updated_at,
            }
        )
    return items


_LIVE_INDICATOR_CACHE: dict[str, tuple[tuple[Any, ...], Any]] = {}


def slim_live_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Rút gọn item cho WS (browser chỉ cần các field hiển thị) → giảm ~35% băng thông/parse."""
    fields = (
        "symbol", "price", "chg1m", "chg5m", "chg15m", "chg1h",
        "legDurationMin", "volRatio5m", "takerBuy5m", "score", "state",
        "tier", "warnings", "funding_neg", "mcap", "mcap_source",
        "qv24_usd", "funding", "basis", "live_ts",
    )
    items = [
        {k: item.get(k) for k in fields}
        for item in payload.get("items", [])
    ]
    return {**payload, "items": items, "count": len(items)}


async def build_live_payload(
    database: Any,
    live_store: Any,
    poller: Any,
    settings: Settings,
    *,
    rows: list[Any] | None = None,
    slim: bool = False,
) -> dict[str, Any]:
    """Đọc symbol universe từ DB + RAM live/poller → payload /api/live & /ws/live."""
    if rows is None:
        rows = await load_universe_rows(database)
    live_prices = live_store.all() if live_store is not None else {}
    tiers = (
        {sym: st.tier for sym, st in poller.states.items()}
        if poller is not None and hasattr(poller, "states")
        else {}
    )
    bars_by_symbol = (
        poller._bars
        if poller is not None and hasattr(poller, "_bars")
        else {}
    )
    recent = set(getattr(poller, "_recent_signals", set())) if poller else set()
    armed = set(getattr(poller, "_armed_open", set())) if poller else set()
    if len(_LIVE_INDICATOR_CACHE) > 2000:
        _LIVE_INDICATOR_CACHE.clear()
    items = build_live_items(
        rows,
        live_prices,
        tiers=tiers,
        bars_by_symbol=bars_by_symbol,
        recent_signals=recent,
        armed_open=armed,
        settings=settings,
        indicator_cache=_LIVE_INDICATOR_CACHE,
    )
    payload = {
        "items": items,
        "count": len(items),
        "ws_age_s": live_store.age_s() if live_store is not None else None,
        "ws_connected": bool(getattr(live_store, "connected", False))
        if live_store is not None
        else False,
    }
    return slim_live_payload(payload) if slim else payload
