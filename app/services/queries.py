"""Query API cho signals & klines (P2-D), gom SQL khỏi route."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Kline1m, PaperTrade, Signal


def serialize_signal(row: Signal) -> dict[str, Any]:
    return {
        "id": row.id,
        "symbol": row.symbol,
        "trigger_time": row.trigger_time,
        "detected_at": row.detected_at,
        "trigger_price": row.trigger_price,
        "leg_start_at": row.leg_start_at,
        "leg_duration_min": row.leg_duration_min,
        "base_low": row.base_low,
        "leg_gain_pct": row.leg_gain_pct,
        "chg_1m_pct": row.chg_1m_pct,
        "chg_5m_pct": row.chg_5m_pct,
        "chg_15m_pct": row.chg_15m_pct,
        "chg_1h_pct": row.chg_1h_pct,
        "qv_5m": row.qv_5m,
        "vol_ratio_5m": row.vol_ratio_5m,
        "taker_buy_1m": row.taker_buy_1m,
        "taker_buy_5m": row.taker_buy_5m,
        "score": row.score,
        "market_cap_usd": row.market_cap_usd,
        "qv24_usd": row.qv24_usd,
        "funding_rate": row.funding_rate,
        "basis_pct": row.basis_pct,
        "flags": row.flags or {},
        "alert_status": str(row.alert_status),
        "outcome_status": str(row.outcome_status),
        "peak_price": row.peak_price,
        "peak_at": row.peak_at,
        "peak_pct": row.peak_pct,
        "trough_price": row.trough_price,
        "trough_at": row.trough_at,
        "max_dd_from_peak_pct": row.max_dd_from_peak_pct,
        "trough_vs_trigger_pct": row.trough_vs_trigger_pct,
        "time_to_peak_min": row.time_to_peak_min,
        "time_to_trough_min": row.time_to_trough_min,
        "pump_duration_min": row.pump_duration_min,
        "dump_duration_min": row.dump_duration_min,
        "ret_5m_pct": row.ret_5m_pct,
        "ret_15m_pct": row.ret_15m_pct,
        "ret_30m_pct": row.ret_30m_pct,
        "ret_60m_pct": row.ret_60m_pct,
        "ret_120m_pct": row.ret_120m_pct,
        "label": str(row.label) if row.label is not None else None,
        "outcome_evaluated_at": row.outcome_evaluated_at,
    }


def serialize_paper_trade(row: PaperTrade) -> dict[str, Any]:
    return {
        "id": row.id,
        "signal_id": row.signal_id,
        "strategy": str(row.strategy),
        "symbol": row.symbol,
        "status": str(row.status),
        "armed_until": row.armed_until,
        "confirmed_at": row.confirmed_at,
        "opened_at": row.opened_at,
        "closed_at": row.closed_at,
        "entry_ref_price": row.entry_ref_price,
        "entry_price": row.entry_price,
        "stop_price": row.stop_price,
        "tp_price": row.tp_price,
        "expires_at": row.expires_at,
        "peak_ref_price": row.peak_ref_price,
        "notional_usd": row.notional_usd,
        "fees_usd": row.fees_usd,
        "slippage_usd": row.slippage_usd,
        "funding_usd": row.funding_usd,
        "funding_events": row.funding_events or [],
        "exit_ref_price": row.exit_ref_price,
        "exit_price": row.exit_price,
        "exit_reason": str(row.exit_reason) if row.exit_reason is not None else None,
        "pnl_pct_gross": row.pnl_pct_gross,
        "pnl_pct_net": row.pnl_pct_net,
        "pnl_usd": row.pnl_usd,
        "mfe_pct": row.mfe_pct,
        "mae_pct": row.mae_pct,
        "last_processed_bar": row.last_processed_bar,
        "meta": row.meta or {},
    }


async def list_signals(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    from_ms: int | None = None,
    to_ms: int | None = None,
    label: str | None = None,
    symbol: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    if session_factory is None:
        return {"items": [], "page": page, "page_size": page_size, "total": 0}
    conditions = []
    if from_ms is not None:
        conditions.append(Signal.trigger_time >= from_ms)
    if to_ms is not None:
        conditions.append(Signal.trigger_time <= to_ms)
    if label:
        conditions.append(Signal.label == label.upper())
    if symbol:
        conditions.append(Signal.symbol == symbol.upper())
    async with session_factory() as session:
        stmt = select(Signal)
        count_stmt = select(func.count()).select_from(Signal)
        for cond in conditions:
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)
        total = int((await session.scalar(count_stmt)) or 0)
        rows = (
            await session.execute(
                stmt.order_by(Signal.trigger_time.desc(), Signal.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars().all()
    return {
        "items": [serialize_signal(r) for r in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


async def list_paper_trades(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    strategy: str | None = None,
    status: str | None = None,
    symbol: str | None = None,
    from_ms: int | None = None,
    to_ms: int | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    if session_factory is None:
        return {"items": [], "page": page, "page_size": page_size, "total": 0}
    conditions = []
    if strategy:
        conditions.append(PaperTrade.strategy == strategy.upper())
    if status:
        conditions.append(PaperTrade.status == status.upper())
    if symbol:
        conditions.append(PaperTrade.symbol == symbol.upper())
    if from_ms is not None:
        conditions.append(Signal.trigger_time >= from_ms)
    if to_ms is not None:
        conditions.append(Signal.trigger_time <= to_ms)
    async with session_factory() as session:
        stmt = (
            select(PaperTrade, Signal)
            .join(Signal, PaperTrade.signal_id == Signal.id, isouter=True)
        )
        count_stmt = (
            select(func.count())
            .select_from(PaperTrade)
            .join(Signal, PaperTrade.signal_id == Signal.id, isouter=True)
        )
        for cond in conditions:
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)
        total = int((await session.scalar(count_stmt)) or 0)
        rows = (
            await session.execute(
                stmt.order_by(PaperTrade.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    items = []
    for trade, signal in rows:
        item = serialize_paper_trade(trade)
        if signal is not None:
            item["trigger_time"] = signal.trigger_time
            item["signal_score"] = signal.score
            item["signal_trigger_price"] = signal.trigger_price
            item["signal_outcome_status"] = str(signal.outcome_status)
            item["signal_label"] = (
                str(signal.label) if signal.label is not None else None
            )
            item["signal_market_cap_usd"] = signal.market_cap_usd
        items.append(item)
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
    }


async def get_signal_detail(
    session_factory: async_sessionmaker[AsyncSession] | None, signal_id: int
) -> dict[str, Any] | None:
    if session_factory is None:
        return None
    async with session_factory() as session:
        row = await session.get(Signal, signal_id)
        if row is None:
            return None
        trades = (
            await session.execute(
                select(PaperTrade)
                .where(PaperTrade.signal_id == signal_id)
                .order_by(PaperTrade.id.asc())
            )
        ).scalars().all()
    data = serialize_signal(row)
    data["paper_trades"] = [serialize_paper_trade(t) for t in trades]
    return data


def aggregate_timeframe(
    bars: list[Mapping[str, Any]], timeframe_ms: int
) -> list[dict[str, Any]]:
    """Gộp nến 1m (tăng dần) thành khung timeframe_ms (5m/15m)."""
    buckets: dict[int, dict[str, Any]] = {}
    for bar in sorted(bars, key=lambda b: int(b["open_time"])):
        open_time = int(bar["open_time"])
        bucket_t = open_time - (open_time % timeframe_ms)
        bucket = buckets.get(bucket_t)
        if bucket is None:
            buckets[bucket_t] = {
                "open_time": bucket_t,
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume_base": float(bar.get("volume_base", 0.0)),
                "quote_volume": float(bar.get("quote_volume", 0.0)),
                "trades": int(bar.get("trades", 0)),
                "taker_buy_base": float(bar.get("taker_buy_base", 0.0)),
                "taker_buy_quote": float(bar.get("taker_buy_quote", 0.0)),
            }
        else:
            bucket["high"] = max(bucket["high"], float(bar["high"]))
            bucket["low"] = min(bucket["low"], float(bar["low"]))
            bucket["close"] = float(bar["close"])
            bucket["volume_base"] += float(bar.get("volume_base", 0.0))
            bucket["quote_volume"] += float(bar.get("quote_volume", 0.0))
            bucket["trades"] += int(bar.get("trades", 0))
            bucket["taker_buy_base"] += float(bar.get("taker_buy_base", 0.0))
            bucket["taker_buy_quote"] += float(bar.get("taker_buy_quote", 0.0))
    return [buckets[key] for key in sorted(buckets)]


def aggregate_5m(bars: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Gộp nến 1m (tăng dần) thành 5m; bucket = floor(open_time/300000)*300000."""
    return aggregate_timeframe(bars, 300_000)


def aggregate_15m(bars: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Gộp nến 1m (tăng dần) thành 15m; bucket = floor(open_time/900000)*900000."""
    return aggregate_timeframe(bars, 900_000)


async def get_klines(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    symbol: str,
    interval: str = "1m",
    limit: int = 200,
    before_ms: int | None = None,
) -> list[dict[str, Any]]:
    if session_factory is None:
        return []
    multiplier = {"5m": 5, "15m": 15}.get(interval, 1)
    fetch_limit = limit * multiplier
    async with session_factory() as session:
        stmt = select(Kline1m).where(Kline1m.symbol == symbol.upper())
        if before_ms is not None:
            stmt = stmt.where(Kline1m.open_time < before_ms)
        rows = (
            await session.execute(
                stmt.order_by(Kline1m.open_time.desc()).limit(fetch_limit)
            )
        ).scalars().all()
    bars = [
        {
            "open_time": row.open_time,
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume_base": row.volume_base,
            "quote_volume": row.quote_volume,
            "trades": row.trades,
            "taker_buy_base": row.taker_buy_base,
            "taker_buy_quote": row.taker_buy_quote,
        }
        for row in reversed(rows)
    ]
    if interval == "5m":
        bars = aggregate_5m(bars)[-limit:]
    elif interval == "15m":
        bars = aggregate_15m(bars)[-limit:]
    return bars
