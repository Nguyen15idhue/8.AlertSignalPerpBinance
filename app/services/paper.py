"""Paper trading A/B (P3-B): hàm thuần + repository + engine.

- Chỉ mô phỏng trên nến 1m đã đóng; không đặt lệnh thật.
- A_IMMEDIATE: entry tại close nến tín hiệu (trigger_time), stop high_5m×1.01,
  TP entry×0.95, hết hạn trigger+60' (chỉ xét nến t+1..t+60).
- B_CONFIRM: ARMED tới trigger+90', peak_ref khởi tạo high[t], cập nhật mỗi nến
  đóng k≥t+1; xác nhận close/peak_ref−1 ≤ −2% và taker_buy_3m ≤ 0.45; entry tại
  close nến xác nhận; stop peak_ref×1.005; hết hạn min(opened+60', trigger+120').
- Slippage chỉ nằm trong entry_price/exit_price hiệu dụng, không trừ lần 2.
- Funding theo lịch T + fundingIntervalHours (fallback 8h), settlement trong
  (opened_at, closed_at], dương = short nhận.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import (
    FundingQuoteRow,
    Kline1m,
    Notification,
    PaperSkip,
    PaperTrade,
    Signal,
    Symbol,
)
from app.services.telegram import format_dump_confirm_message

logger = logging.getLogger(__name__)

BAR_MS = 60_000
HOUR_MS = 3_600_000
DEFAULT_FUNDING_INTERVAL_HOURS = 8
STRATEGY_A = "A_IMMEDIATE"
STRATEGY_B = "B_CONFIRM"
STRATEGIES = (STRATEGY_A, STRATEGY_B)
OPEN_EXPIRY_GRACE_MS = 30_000


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class Bar:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    quote_volume: float = 0.0
    taker_buy_quote: float = 0.0
    taker_buy_3m: float | None = None


@dataclass(slots=True)
class FundingQuote:
    time_ms: int
    mark_price: float
    funding_rate: float


@dataclass(slots=True)
class PaperTradeState:
    signal_id: int
    strategy: str
    symbol: str
    status: str
    id: int | None = None
    armed_until: int | None = None
    confirmed_at: int | None = None
    opened_at: int | None = None
    entry_ref_price: float | None = None
    entry_price: float | None = None
    stop_price: float | None = None
    tp_price: float | None = None
    expires_at: int | None = None
    peak_ref_price: float | None = None
    notional_usd: float = 100.0
    fees_usd: float = 0.0
    slippage_usd: float = 0.0
    funding_usd: float = 0.0
    funding_events: list[dict[str, Any]] | None = None
    closed_at: int | None = None
    exit_ref_price: float | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    pnl_pct_gross: float | None = None
    pnl_pct_net: float | None = None
    pnl_usd: float | None = None
    mfe_pct: float | None = None
    mae_pct: float | None = None
    last_processed_bar: int | None = None
    meta: dict[str, Any] | None = None


@dataclass(slots=True)
class PaperNotification:
    kind: str
    dedupe_key: str
    signal_id: int
    chat_id: str
    text: str
    expires_at: int | None
    created_at: int


@dataclass(slots=True)
class SignalForPaper:
    id: int
    symbol: str
    trigger_time: int
    trigger_price: float


@dataclass(slots=True)
class SignalHighs:
    high_t: float
    high_5m: float


def _f(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def bar_from_mapping(raw: Mapping[str, Any]) -> Bar | None:
    open_time = _f(raw.get("open_time"))
    open_p = _f(raw.get("open"))
    high = _f(raw.get("high"))
    low = _f(raw.get("low"))
    close = _f(raw.get("close"))
    if None in (open_time, open_p, high, low, close):
        return None
    return Bar(
        open_time=int(open_time),
        open=float(open_p),
        high=float(high),
        low=float(low),
        close=float(close),
        quote_volume=_f(raw.get("quote_volume")) or 0.0,
        taker_buy_quote=_f(raw.get("taker_buy_quote")) or 0.0,
        taker_buy_3m=_f(raw.get("taker_buy_3m")),
    )


def bars_from_mappings(raw_bars: Sequence[Mapping[str, Any]]) -> list[Bar]:
    result = [b for b in (bar_from_mapping(r) for r in raw_bars) if b is not None]
    result.sort(key=lambda b: b.open_time)
    return result


def taker_buy_3m_at(bars: Sequence[Bar], index: int) -> float | None:
    """Taker-buy 3 nến kết thúc tại bars[index]; None nếu thiếu mẫu số."""
    if index < 0 or index >= len(bars):
        return None
    if bars[index].taker_buy_3m is not None:
        return bars[index].taker_buy_3m
    window = bars[max(0, index - 2) : index + 1]
    if len(window) < 3:
        return None
    qv = sum(b.quote_volume for b in window)
    if qv <= 0:
        return None
    return sum(b.taker_buy_quote for b in window) / qv


def _clone(state: PaperTradeState) -> PaperTradeState:
    return replace(
        state,
        meta=dict(state.meta) if state.meta is not None else None,
        funding_events=(
            [dict(e) for e in state.funding_events]
            if state.funding_events is not None
            else None
        ),
    )


def create_a_trade(
    *,
    signal_id: int,
    symbol: str,
    trigger_time: int,
    trigger_price: float,
    high_t: float | None,
    high_5m: float,
    settings: Settings,
) -> PaperTradeState:
    slip = settings.paper_slippage_rate
    entry_ref = float(trigger_price)
    entry_price = entry_ref * (1.0 - slip)
    stop = float(high_5m) * (1.0 + settings.a_stop_buffer_pct / 100.0)
    tp = entry_price * (1.0 - settings.paper_tp_pct / 100.0)
    expires_at = min(
        trigger_time + settings.paper_max_hold_min * BAR_MS,
        trigger_time + settings.paper_hard_timeout_from_signal_min * BAR_MS,
    )
    notional = float(settings.paper_notional_usd)
    qty = notional / entry_price if entry_price > 0 else 0.0
    return PaperTradeState(
        signal_id=signal_id,
        strategy=STRATEGY_A,
        symbol=symbol,
        status="OPEN",
        opened_at=trigger_time,
        entry_ref_price=entry_ref,
        entry_price=entry_price,
        stop_price=stop,
        tp_price=tp,
        expires_at=expires_at,
        notional_usd=notional,
        slippage_usd=qty * (entry_ref - entry_price),
        meta={
            "trigger_time": trigger_time,
            "signal_high": float(high_t if high_t is not None else trigger_price),
            "high_5m": float(high_5m),
        },
    )


def create_b_trade(
    *,
    signal_id: int,
    symbol: str,
    trigger_time: int,
    trigger_price: float,
    high_t: float | None,
    settings: Settings,
) -> PaperTradeState:
    armed_until = trigger_time + settings.b_arm_min * BAR_MS
    peak_ref = float(high_t if high_t is not None else trigger_price)
    return PaperTradeState(
        signal_id=signal_id,
        strategy=STRATEGY_B,
        symbol=symbol,
        status="ARMED",
        armed_until=armed_until,
        peak_ref_price=peak_ref,
        notional_usd=float(settings.paper_notional_usd),
        meta={
            "trigger_time": trigger_time,
            "signal_high": peak_ref,
            "trigger_price": float(trigger_price),
        },
    )


def expire_armed_if_due(
    state: PaperTradeState,
    *,
    now_ms_value: int,
    reason: str = "NO_CONFIRM",
) -> PaperTradeState:
    if state.status != "ARMED" or state.armed_until is None:
        return state
    if now_ms_value < state.armed_until:
        return state
    new = _clone(state)
    new.status = "EXPIRED"
    meta = new.meta or {}
    meta["expired_reason"] = reason
    meta["expired_at"] = state.armed_until
    new.meta = meta
    return new


def process_b_bar(
    state: PaperTradeState,
    bar: Bar,
    *,
    taker_buy_3m: float | None,
    now_ms_value: int,
    settings: Settings,
    funding_rate: float | None = None,
    basis_pct: float | None = None,
) -> PaperTradeState:
    """Xử lý 1 nến đóng cho B ARMED: cập nhật peak_ref, xác nhận hoặc expire."""
    if state.status != "ARMED":
        return state
    meta = state.meta or {}
    trigger_time = int(meta.get("trigger_time", state.armed_until or bar.open_time))
    if bar.open_time < trigger_time:
        return state
    close_time = bar.open_time + BAR_MS
    armed_until = state.armed_until or (trigger_time + settings.b_arm_min * BAR_MS)
    if close_time > armed_until:
        # Nến kết thúc ngoài cửa sổ arm: không được dùng để xác nhận.
        return expire_armed_if_due(
            _clone(state), now_ms_value=armed_until, reason="NO_CONFIRM"
        )

    peak_ref = max(
        float(state.peak_ref_price or bar.high), float(bar.high)
    )
    drawdown = bar.close / peak_ref - 1.0 if peak_ref > 0 else 0.0
    confirm = (
        drawdown <= -abs(settings.b_drawdown_pct) / 100.0
        and taker_buy_3m is not None
        and taker_buy_3m <= settings.b_taker_buy_3m_max
    )
    if confirm:
        lag_ms = now_ms_value - close_time
        if lag_ms > settings.b_confirm_max_lag_sec * 1000:
            new = _clone(state)
            new.status = "EXPIRED"
            m = dict(meta)
            m["expired_reason"] = "MISSED_DATA"
            m["expired_at"] = now_ms_value
            m["missed_confirm_bar"] = bar.open_time
            new.meta = m
            return new
        if settings.paper_b_filter_risk and (
            (
                funding_rate is not None
                and funding_rate <= settings.flag_funding_neg / 100.0
            )
            or (basis_pct is not None and basis_pct <= settings.flag_basis_neg)
        ):
            new = _clone(state)
            new.status = "EXPIRED"
            new.peak_ref_price = peak_ref
            m = dict(meta)
            m["expired_reason"] = "RISK_FILTER"
            m["expired_at"] = now_ms_value
            m["risk_filter"] = {
                "funding_rate": funding_rate,
                "basis_pct": basis_pct,
            }
            new.meta = m
            return new
        slip = settings.paper_slippage_rate
        entry_ref = float(bar.close)
        entry_price = entry_ref * (1.0 - slip)
        stop = peak_ref * (1.0 + settings.b_stop_buffer_pct / 100.0)
        tp = entry_price * (1.0 - settings.paper_tp_pct / 100.0)
        expires_at = min(
            close_time + settings.paper_max_hold_min * BAR_MS,
            trigger_time + settings.paper_hard_timeout_from_signal_min * BAR_MS,
        )
        new = _clone(state)
        new.status = "OPEN"
        new.confirmed_at = close_time
        new.opened_at = close_time
        new.entry_ref_price = entry_ref
        new.entry_price = entry_price
        new.stop_price = stop
        new.tp_price = tp
        new.expires_at = expires_at
        new.peak_ref_price = peak_ref
        new.last_processed_bar = bar.open_time
        notional = float(state.notional_usd)
        qty = notional / entry_price if entry_price > 0 else 0.0
        new.slippage_usd = qty * (entry_ref - entry_price)
        m = dict(meta)
        m["confirm_taker_buy_3m"] = taker_buy_3m
        m["confirm_drawdown_pct"] = drawdown * 100.0
        new.meta = m
        return new

    new = _clone(state)
    new.peak_ref_price = peak_ref
    new.last_processed_bar = bar.open_time
    if close_time >= armed_until:
        new.status = "EXPIRED"
        m = dict(meta)
        m["expired_reason"] = "NO_CONFIRM"
        m["expired_at"] = armed_until
        new.meta = m
    return new


def generate_settlement_times(
    opened_at: int,
    closed_at: int,
    next_funding_ms: int | None,
    interval_hours: float = DEFAULT_FUNDING_INTERVAL_HOURS,
) -> list[int]:
    """Các mốc settlement t_f nằm trong (opened_at, closed_at] theo lịch T + k×interval."""
    if closed_at <= opened_at:
        return []
    hours = float(interval_hours)
    if not math.isfinite(hours) or hours <= 0:
        hours = float(DEFAULT_FUNDING_INTERVAL_HOURS)
    interval = int(round(hours * HOUR_MS))
    if interval <= 0:
        interval = DEFAULT_FUNDING_INTERVAL_HOURS * HOUR_MS
    if next_funding_ms is not None:
        anchor = int(next_funding_ms)
    else:
        # Thiếu T → mặc định 8h theo chuẩn Binance, căn theo mốc epoch (00/08/16 UTC).
        anchor = (opened_at // interval) * interval + interval
    k = math.floor((opened_at - anchor) / interval) + 1
    result: list[int] = []
    guard = 0
    while guard < 1000:
        t = anchor + k * interval
        if t > closed_at:
            break
        if t > opened_at:
            result.append(int(t))
        k += 1
        guard += 1
    return result


def compute_funding(
    qty: float,
    settlement_times: Sequence[int],
    quotes: Sequence[FundingQuote],
) -> tuple[float, list[dict[str, Any]]]:
    """funding_usd = Σ qty×mark(t_f)×rate(t_f); dương = short nhận. Quote cuối ≤ t_f."""
    ordered_quotes = sorted(quotes, key=lambda q: q.time_ms)
    total = 0.0
    events: list[dict[str, Any]] = []
    for t_f in sorted(settlement_times):
        chosen: FundingQuote | None = None
        for quote in ordered_quotes:
            if quote.time_ms <= t_f:
                chosen = quote
            else:
                break
        if chosen is None:
            events.append(
                {
                    "time_ms": int(t_f),
                    "quote_ts_ms": None,
                    "mark_price": None,
                    "funding_rate": None,
                    "usd": 0.0,
                    "missing": True,
                }
            )
            continue
        usd = float(qty) * float(chosen.mark_price) * float(chosen.funding_rate)
        total += usd
        events.append(
            {
                "time_ms": int(t_f),
                "quote_ts_ms": int(chosen.time_ms),
                "mark_price": float(chosen.mark_price),
                "funding_rate": float(chosen.funding_rate),
                "usd": usd,
                "missing": False,
            }
        )
    return total, events


def _apply_close(
    state: PaperTradeState,
    *,
    exit_ref: float,
    exit_reason: str,
    closed_at: int,
    settings: Settings,
    funding_quotes: Sequence[FundingQuote] = (),
    next_funding_ms: int | None = None,
    funding_interval_hours: float = DEFAULT_FUNDING_INTERVAL_HOURS,
) -> PaperTradeState:
    new = _clone(state)
    assert new.opened_at is not None and new.entry_price is not None
    assert new.entry_ref_price is not None
    entry_price = float(new.entry_price)
    exit_price = float(exit_ref) * (1.0 + settings.paper_slippage_rate)
    notional = float(new.notional_usd)
    qty = notional / entry_price if entry_price > 0 else 0.0
    fees_usd = (
        notional
        * settings.paper_fee_rate
        * (1.0 + exit_price / entry_price)
    )
    settlements = generate_settlement_times(
        new.opened_at,
        closed_at,
        next_funding_ms,
        funding_interval_hours,
    )
    funding_usd, funding_events = compute_funding(qty, settlements, funding_quotes)
    gross_pct = (entry_price - exit_price) / entry_price * 100.0
    fee_pct = fees_usd / notional * 100.0 if notional > 0 else 0.0
    funding_pct = funding_usd / notional * 100.0 if notional > 0 else 0.0
    net_pct = gross_pct - fee_pct + funding_pct
    pnl_usd = notional * net_pct / 100.0
    entry_slip_usd = qty * (float(new.entry_ref_price) - entry_price)
    exit_slip_usd = qty * (exit_price - float(exit_ref))
    new.status = "CLOSED"
    new.closed_at = closed_at
    new.exit_ref_price = float(exit_ref)
    new.exit_price = exit_price
    new.exit_reason = exit_reason
    new.fees_usd = fees_usd
    new.funding_usd = funding_usd
    new.funding_events = funding_events
    new.pnl_pct_gross = gross_pct
    new.pnl_pct_net = net_pct
    new.pnl_usd = pnl_usd
    new.slippage_usd = entry_slip_usd + exit_slip_usd
    if any(e.get("missing") for e in funding_events):
        m = dict(new.meta or {})
        m["funding_incomplete"] = True
        m["missing_funding_times"] = [
            e["time_ms"] for e in funding_events if e.get("missing")
        ]
        new.meta = m
    if new.mfe_pct is None:
        new.mfe_pct = 0.0
    if new.mae_pct is None:
        new.mae_pct = 0.0
    return new


def process_open_bar(
    state: PaperTradeState,
    bar: Bar,
    *,
    settings: Settings,
    funding_quotes: Sequence[FundingQuote] = (),
    next_funding_ms: int | None = None,
    funding_interval_hours: float = DEFAULT_FUNDING_INTERVAL_HOURS,
) -> PaperTradeState:
    """Xử lý 1 nến đóng cho trade OPEN; thứ tự gap open → SL-first → TIME."""
    if state.status != "OPEN":
        return state
    if state.opened_at is None or state.expires_at is None:
        return state
    if bar.open_time < state.opened_at:
        return state
    close_time = bar.open_time + BAR_MS
    if close_time > state.expires_at:
        return state
    entry_price = float(state.entry_price or 0.0)
    if entry_price <= 0:
        return state
    new = _clone(state)
    cand_mfe = max(0.0, (entry_price - float(bar.low)) / entry_price * 100.0)
    cand_mae = max(0.0, (float(bar.high) - entry_price) / entry_price * 100.0)
    new.mfe_pct = max(float(new.mfe_pct or 0.0), cand_mfe)
    new.mae_pct = max(float(new.mae_pct or 0.0), cand_mae)

    stop = float(new.stop_price or 0.0)
    tp = float(new.tp_price or 0.0)
    exit_ref: float | None = None
    exit_reason: str | None = None
    if stop > 0 and float(bar.open) >= stop:
        exit_ref, exit_reason = float(bar.open), "SL"
    elif tp > 0 and float(bar.open) <= tp:
        exit_ref, exit_reason = float(bar.open), "TP"
    else:
        hit_sl = stop > 0 and float(bar.high) >= stop
        hit_tp = tp > 0 and float(bar.low) <= tp
        if hit_sl:
            # Cùng nến chạm cả SL và TP → tính SL trước (thận trọng).
            exit_ref, exit_reason = stop, "SL"
        elif hit_tp:
            exit_ref, exit_reason = tp, "TP"
    if exit_ref is not None and exit_reason is not None:
        new.last_processed_bar = bar.open_time
        return _apply_close(
            new,
            exit_ref=exit_ref,
            exit_reason=exit_reason,
            closed_at=close_time,
            settings=settings,
            funding_quotes=funding_quotes,
            next_funding_ms=next_funding_ms,
            funding_interval_hours=funding_interval_hours,
        )
    if close_time == state.expires_at:
        new.last_processed_bar = bar.open_time
        return _apply_close(
            new,
            exit_ref=float(bar.close),
            exit_reason="TIME",
            closed_at=close_time,
            settings=settings,
            funding_quotes=funding_quotes,
            next_funding_ms=next_funding_ms,
            funding_interval_hours=funding_interval_hours,
        )
    new.last_processed_bar = bar.open_time
    return new


def cancel_trade(
    state: PaperTradeState,
    *,
    reason: str,
    now_ms_value: int,
) -> PaperTradeState:
    if state.status not in ("ARMED", "OPEN"):
        return state
    new = _clone(state)
    meta = dict(new.meta or {})
    if new.status == "ARMED":
        new.status = "EXPIRED"
        meta["expired_reason"] = reason
        meta["expired_at"] = now_ms_value
    else:
        new.status = "CANCELLED"
        meta["cancel_reason"] = reason
        meta["cancelled_at"] = now_ms_value
    new.meta = meta
    return new


def compute_slippage_sensitivity(
    state: PaperTradeState,
    *,
    settings: Settings,
    slippage_rates: Sequence[float] = (0.0010, 0.0025, 0.0050),
) -> list[dict[str, Any]]:
    """Bảng độ nhạy slippage XẤP XỈ từ entry_ref/exit_ref đã lưu.

    Giữ nguyên mức TP/SL gốc, KHÔNG chạy lại state machine, chỉ thay slippage vào
    giá hiệu dụng để ước lượng độ nhạy (không phải kết quả chính).
    """
    if (
        state.status != "CLOSED"
        or state.entry_ref_price is None
        or state.exit_ref_price is None
        or state.entry_ref_price <= 0
    ):
        return []
    notional = float(state.notional_usd)
    entry_ref = float(state.entry_ref_price)
    exit_ref = float(state.exit_ref_price)
    funding_usd = float(state.funding_usd or 0.0)
    funding_pct = funding_usd / notional * 100.0 if notional > 0 else 0.0
    rows: list[dict[str, Any]] = []
    for slip in slippage_rates:
        s = float(slip)
        entry_price = entry_ref * (1.0 - s)
        exit_price = exit_ref * (1.0 + s)
        if entry_price <= 0:
            continue
        fees_usd = (
            notional * settings.paper_fee_rate * (1.0 + exit_price / entry_price)
        )
        gross_pct = (entry_price - exit_price) / entry_price * 100.0
        fee_pct = fees_usd / notional * 100.0 if notional > 0 else 0.0
        net_pct = gross_pct - fee_pct + funding_pct
        rows.append(
            {
                "slippage_rate": s,
                "slippage_pct": s * 100.0,
                "entry_price": entry_price,
                "exit_price": exit_price,
                "pnl_pct_gross": gross_pct,
                "fee_pct": fee_pct,
                "funding_pct": funding_pct,
                "pnl_pct_net": net_pct,
                "pnl_usd": notional * net_pct / 100.0,
                "approximate": True,
            }
        )
    return rows


def trade_state_to_fields(state: PaperTradeState) -> dict[str, Any]:
    return {
        "signal_id": state.signal_id,
        "strategy": state.strategy,
        "symbol": state.symbol,
        "status": state.status,
        "armed_until": state.armed_until,
        "confirmed_at": state.confirmed_at,
        "opened_at": state.opened_at,
        "entry_ref_price": state.entry_ref_price,
        "entry_price": state.entry_price,
        "stop_price": state.stop_price,
        "tp_price": state.tp_price,
        "expires_at": state.expires_at,
        "peak_ref_price": state.peak_ref_price,
        "notional_usd": state.notional_usd,
        "fees_usd": state.fees_usd,
        "slippage_usd": state.slippage_usd,
        "funding_usd": state.funding_usd,
        "funding_events": state.funding_events,
        "closed_at": state.closed_at,
        "exit_ref_price": state.exit_ref_price,
        "exit_price": state.exit_price,
        "exit_reason": state.exit_reason,
        "pnl_pct_gross": state.pnl_pct_gross,
        "pnl_pct_net": state.pnl_pct_net,
        "pnl_usd": state.pnl_usd,
        "mfe_pct": state.mfe_pct,
        "mae_pct": state.mae_pct,
        "last_processed_bar": state.last_processed_bar,
        "meta": state.meta,
    }


def trade_state_from_orm(row: PaperTrade) -> PaperTradeState:
    return PaperTradeState(
        id=int(row.id),
        signal_id=int(row.signal_id),
        strategy=str(row.strategy),
        symbol=row.symbol,
        status=str(row.status),
        armed_until=row.armed_until,
        confirmed_at=row.confirmed_at,
        opened_at=row.opened_at,
        entry_ref_price=row.entry_ref_price,
        entry_price=row.entry_price,
        stop_price=row.stop_price,
        tp_price=row.tp_price,
        expires_at=row.expires_at,
        peak_ref_price=row.peak_ref_price,
        notional_usd=float(row.notional_usd or 0.0),
        fees_usd=float(row.fees_usd or 0.0),
        slippage_usd=float(row.slippage_usd or 0.0),
        funding_usd=float(row.funding_usd or 0.0),
        funding_events=list(row.funding_events) if row.funding_events else None,
        closed_at=row.closed_at,
        exit_ref_price=row.exit_ref_price,
        exit_price=row.exit_price,
        exit_reason=str(row.exit_reason) if row.exit_reason is not None else None,
        pnl_pct_gross=row.pnl_pct_gross,
        pnl_pct_net=row.pnl_pct_net,
        pnl_usd=row.pnl_usd,
        mfe_pct=row.mfe_pct,
        mae_pct=row.mae_pct,
        last_processed_bar=row.last_processed_bar,
        meta=dict(row.meta) if row.meta else None,
    )


class PaperRepository(Protocol):
    async def list_signals_missing_trades(
        self, limit: int = 200
    ) -> list[SignalForPaper]: ...

    async def has_trade(self, signal_id: int, strategy: str) -> bool: ...

    async def has_skip(self, signal_id: int, strategy: str) -> bool: ...

    async def get_signal_highs(
        self, symbol: str, trigger_time: int
    ) -> SignalHighs | None: ...

    async def count_open_strategy(self, strategy: str) -> int: ...

    async def save_skip(
        self, signal_id: int, strategy: str, reason: str, created_at: int
    ) -> bool: ...

    async def save_trade(self, state: PaperTradeState) -> int | None: ...

    async def update_trade(
        self,
        state: PaperTradeState,
        notification: PaperNotification | None = None,
    ) -> None: ...

    async def list_open_trades(self) -> list[PaperTradeState]: ...

    async def get_bars(
        self, symbol: str, start_ms: int, end_ms: int | None = None
    ) -> list[dict[str, Any]]: ...

    async def is_symbol_delisted(self, symbol: str) -> bool: ...

    async def save_funding_quotes(
        self, rows: Sequence[tuple[str, int, float, float]]
    ) -> int: ...

    async def get_funding_quotes(
        self, symbol: str, from_ms: int, to_ms: int
    ) -> list[FundingQuote]: ...


class SqlPaperRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_signals_missing_trades(
        self, limit: int = 200
    ) -> list[SignalForPaper]:
        def _needs(strategy: str):
            return and_(
                ~exists(
                    select(PaperTrade.id).where(
                        PaperTrade.signal_id == Signal.id,
                        PaperTrade.strategy == strategy,
                    )
                ),
                ~exists(
                    select(PaperSkip.id).where(
                        PaperSkip.signal_id == Signal.id,
                        PaperSkip.strategy == strategy,
                    )
                ),
            )

        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Signal)
                    .where(or_(_needs(STRATEGY_A), _needs(STRATEGY_B)))
                    .order_by(Signal.trigger_time.asc(), Signal.id.asc())
                    .limit(limit)
                )
            ).scalars().all()
            return [
                SignalForPaper(
                    id=int(r.id),
                    symbol=r.symbol,
                    trigger_time=int(r.trigger_time),
                    trigger_price=float(r.trigger_price),
                )
                for r in rows
            ]

    async def has_trade(self, signal_id: int, strategy: str) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(PaperTrade.id).where(
                    PaperTrade.signal_id == signal_id,
                    PaperTrade.strategy == strategy,
                )
            )
            return value is not None

    async def has_skip(self, signal_id: int, strategy: str) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(PaperSkip.id).where(
                    PaperSkip.signal_id == signal_id,
                    PaperSkip.strategy == strategy,
                )
            )
            return value is not None

    async def get_signal_highs(
        self, symbol: str, trigger_time: int
    ) -> SignalHighs | None:
        start = trigger_time - 5 * BAR_MS
        end = trigger_time - BAR_MS
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Kline1m)
                    .where(
                        Kline1m.symbol == symbol,
                        Kline1m.open_time >= start,
                        Kline1m.open_time <= end,
                    )
                    .order_by(Kline1m.open_time.asc())
                    .limit(5)
                )
            ).scalars().all()
        if not rows:
            return None
        highs = [float(r.high) for r in rows]
        return SignalHighs(high_t=highs[-1], high_5m=max(highs))

    async def count_open_strategy(self, strategy: str) -> int:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(PaperTrade)
                .where(
                    PaperTrade.strategy == strategy,
                    PaperTrade.status.in_(("ARMED", "OPEN")),
                )
            )
            return int(value or 0)

    async def save_skip(
        self, signal_id: int, strategy: str, reason: str, created_at: int
    ) -> bool:
        async with self._session_factory() as session:
            session.add(
                PaperSkip(
                    signal_id=signal_id,
                    strategy=strategy,
                    reason=reason,
                    created_at=created_at,
                )
            )
            try:
                await session.commit()
                return True
            except IntegrityError:
                await session.rollback()
                return False

    async def save_trade(self, state: PaperTradeState) -> int | None:
        async with self._session_factory() as session:
            row = PaperTrade(**trade_state_to_fields(state))
            session.add(row)
            try:
                await session.flush()
            except IntegrityError:
                await session.rollback()
                return None
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            return int(row.id)

    async def _write_trade(
        self,
        session: AsyncSession,
        state: PaperTradeState,
        notification: PaperNotification | None,
    ) -> None:
        row = await session.get(PaperTrade, state.id)
        if row is None:
            return
        for key, value in trade_state_to_fields(state).items():
            setattr(row, key, value)
        if notification is not None:
            exists = await session.scalar(
                select(Notification.id).where(
                    Notification.dedupe_key == notification.dedupe_key
                )
            )
            if exists is None:
                session.add(
                    Notification(
                        dedupe_key=notification.dedupe_key,
                        kind=notification.kind,
                        signal_id=notification.signal_id,
                        chat_id=notification.chat_id,
                        text=notification.text,
                        status="PENDING",
                        attempts=0,
                        next_attempt_at=None,
                        expires_at=notification.expires_at,
                        created_at=notification.created_at,
                    )
                )
        await session.commit()

    async def update_trade(
        self,
        state: PaperTradeState,
        notification: PaperNotification | None = None,
    ) -> None:
        if state.id is None:
            return
        async with self._session_factory() as session:
            try:
                await self._write_trade(session, state, notification)
            except IntegrityError:
                await session.rollback()
                # Notification trùng dedupe_key (race) không được chặn cập nhật trade.
                async with self._session_factory() as session2:
                    await self._write_trade(session2, state, None)

    async def list_open_trades(self) -> list[PaperTradeState]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(PaperTrade)
                    .where(PaperTrade.status.in_(("ARMED", "OPEN")))
                    .order_by(PaperTrade.id.asc())
                )
            ).scalars().all()
            return [trade_state_from_orm(r) for r in rows]

    async def get_bars(
        self, symbol: str, start_ms: int, end_ms: int | None = None
    ) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            stmt = select(Kline1m).where(
                Kline1m.symbol == symbol,
                Kline1m.open_time >= start_ms,
            )
            if end_ms is not None:
                stmt = stmt.where(Kline1m.open_time <= end_ms)
            rows = (
                await session.execute(
                    stmt.order_by(Kline1m.open_time.asc()).limit(2000)
                )
            ).scalars().all()
        return [
            {
                "open_time": r.open_time,
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "quote_volume": r.quote_volume,
                "taker_buy_quote": r.taker_buy_quote,
            }
            for r in rows
        ]

    async def is_symbol_delisted(self, symbol: str) -> bool:
        async with self._session_factory() as session:
            status = await session.scalar(
                select(Symbol.status).where(Symbol.symbol == symbol)
            )
            return status is not None and str(status) != "TRADING"

    async def save_funding_quotes(
        self, rows: Sequence[tuple[str, int, float, float]]
    ) -> int:
        if not rows:
            return 0
        values = [
            {
                "symbol": symbol,
                "ts_ms": int(ts_ms),
                "mark_price": float(mark),
                "funding_rate": float(rate),
            }
            for symbol, ts_ms, mark, rate in rows
        ]
        async with self._session_factory() as session:
            stmt = mysql_insert(FundingQuoteRow).values(values)
            stmt = stmt.on_duplicate_key_update(
                mark_price=stmt.inserted.mark_price,
                funding_rate=stmt.inserted.funding_rate,
            )
            await session.execute(stmt)
            await session.commit()
        return len(values)

    async def get_funding_quotes(
        self, symbol: str, from_ms: int, to_ms: int
    ) -> list[FundingQuote]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(FundingQuoteRow)
                    .where(
                        FundingQuoteRow.symbol == symbol,
                        FundingQuoteRow.ts_ms >= from_ms,
                        FundingQuoteRow.ts_ms <= to_ms,
                    )
                    .order_by(FundingQuoteRow.ts_ms.asc())
                )
            ).scalars().all()
        return [
            FundingQuote(
                time_ms=int(r.ts_ms),
                mark_price=float(r.mark_price),
                funding_rate=float(r.funding_rate),
            )
            for r in rows
        ]


class PaperEngine:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: PaperRepository,
        *,
        mark_store: Any | None = None,
        funding_info: Any | None = None,
        clock: Callable[[], int] | None = None,
        quote_retention_ms: int = 24 * HOUR_MS,
        quote_flush_interval_ms: int = 30_000,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._mark_store = mark_store
        self._funding_info = funding_info
        self._clock = clock or now_ms
        self._quote_retention_ms = quote_retention_ms
        self._quote_flush_interval_ms = quote_flush_interval_ms
        self._quotes: dict[str, list[FundingQuote]] = {}
        self._dirty_quotes: list[tuple[str, int, float, float]] = []
        self._last_quote_flush_ms = 0

    def _record_quote(self, symbol: str, now: int) -> None:
        if self._mark_store is None:
            return
        live = self._mark_store.get(symbol)
        if live is None or live.mark is None or live.funding_rate is None:
            return
        quotes = self._quotes.setdefault(symbol, [])
        if quotes and quotes[-1].time_ms >= now:
            return
        quote = FundingQuote(
            time_ms=now,
            mark_price=float(live.mark),
            funding_rate=float(live.funding_rate),
        )
        quotes.append(quote)
        self._dirty_quotes.append(
            (symbol, quote.time_ms, quote.mark_price, quote.funding_rate)
        )
        cutoff = now - self._quote_retention_ms
        if len(quotes) > 2000 or (quotes and quotes[0].time_ms < cutoff):
            self._quotes[symbol] = [q for q in quotes if q.time_ms >= cutoff][-2000:]

    def _merge_quotes(self, symbol: str, quotes: Sequence[FundingQuote]) -> None:
        if not quotes:
            return
        existing = {q.time_ms: q for q in self._quotes.get(symbol, [])}
        for q in quotes:
            existing[q.time_ms] = q
        self._quotes[symbol] = [
            existing[key] for key in sorted(existing)
        ][-2000:]

    async def _flush_quotes(self, *, force: bool = False, now: int | None = None) -> int:
        if not self._dirty_quotes:
            return 0
        current = now if now is not None else self._clock()
        if not force and current - self._last_quote_flush_ms < self._quote_flush_interval_ms:
            return 0
        rows = list(self._dirty_quotes)
        self._dirty_quotes.clear()
        self._last_quote_flush_ms = current
        try:
            saved = await self._repo.save_funding_quotes(rows)
            return saved if isinstance(saved, int) else len(rows)
        except Exception:
            # Giữ lại để lần sau thử ghi tiếp; không làm chết vòng lặp paper.
            self._dirty_quotes = rows + self._dirty_quotes
            logger.exception(
                "Save funding quotes error", extra={"job": "paper"}
            )
            return 0

    def _funding_context(
        self, symbol: str
    ) -> tuple[list[FundingQuote], int | None, float]:
        quotes = list(self._quotes.get(symbol, []))
        next_funding = None
        if self._mark_store is not None:
            live = self._mark_store.get(symbol)
            if live is not None:
                next_funding = live.next_funding_time_ms
        interval = DEFAULT_FUNDING_INTERVAL_HOURS
        if self._funding_info is not None:
            try:
                interval = float(self._funding_info.interval_hours(symbol))
            except Exception:
                interval = float(DEFAULT_FUNDING_INTERVAL_HOURS)
        return quotes, next_funding, interval

    async def ensure_new_trades(
        self, *, now_ms_value: int | None = None
    ) -> dict[str, int]:
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        summary = {"created": 0, "skipped": 0}
        signals = await self._repo.list_signals_missing_trades()
        for sig in signals:
            highs = await self._repo.get_signal_highs(sig.symbol, sig.trigger_time)
            high_t = highs.high_t if highs is not None else sig.trigger_price
            high_5m = highs.high_5m if highs is not None else sig.trigger_price
            for strategy in STRATEGIES:
                if await self._repo.has_trade(sig.id, strategy):
                    continue
                if await self._repo.has_skip(sig.id, strategy):
                    continue
                cap = settings.paper_max_open_per_strategy
                if cap > 0:
                    current_open = await self._repo.count_open_strategy(strategy)
                    if current_open >= cap:
                        saved = await self._repo.save_skip(
                            sig.id, strategy, "MAX_OPEN", now
                        )
                        if saved:
                            summary["skipped"] += 1
                        continue
                if strategy == STRATEGY_A:
                    state = create_a_trade(
                        signal_id=sig.id,
                        symbol=sig.symbol,
                        trigger_time=sig.trigger_time,
                        trigger_price=sig.trigger_price,
                        high_t=high_t,
                        high_5m=high_5m,
                        settings=settings,
                    )
                else:
                    state = create_b_trade(
                        signal_id=sig.id,
                        symbol=sig.symbol,
                        trigger_time=sig.trigger_time,
                        trigger_price=sig.trigger_price,
                        high_t=high_t,
                        settings=settings,
                    )
                saved_id = await self._repo.save_trade(state)
                if saved_id is not None:
                    summary["created"] += 1
        return summary

    def _trigger_time_of(self, state: PaperTradeState) -> int:
        meta = state.meta or {}
        if meta.get("trigger_time") is not None:
            return int(meta["trigger_time"])
        if state.strategy == STRATEGY_A and state.opened_at is not None:
            return int(state.opened_at)
        settings = self._settings_provider()
        if state.armed_until is not None:
            return int(state.armed_until - settings.b_arm_min * BAR_MS)
        return int(state.opened_at or state.last_processed_bar or 0)

    def _dump_confirm_notification(
        self,
        state: PaperTradeState,
        settings: Settings,
        now: int,
    ) -> PaperNotification | None:
        if not settings.tg_notify_dump_confirm:
            return None
        chat_id = settings.telegram_chat_id.strip()
        if not chat_id:
            return None
        meta = state.meta or {}
        text = format_dump_confirm_message(
            state.symbol,
            signal_id=state.signal_id,
            entry_ref_price=state.entry_ref_price or 0.0,
            peak_ref_price=state.peak_ref_price or 0.0,
            drawdown_pct=float(meta.get("confirm_drawdown_pct", 0.0)),
            taker_buy_3m=meta.get("confirm_taker_buy_3m"),
            public_base_url=settings.public_base_url,
        )
        return PaperNotification(
            kind="DUMP_CONFIRM",
            dedupe_key=f"DUMP_CONFIRM:{state.signal_id}",
            signal_id=state.signal_id,
            chat_id=chat_id,
            text=text,
            expires_at=now + settings.tg_alert_ttl_sec * 1000,
            created_at=now,
        )

    async def _process_armed(
        self, state: PaperTradeState, settings: Settings, now: int
    ) -> PaperTradeState:
        symbol = state.symbol
        trigger_time = self._trigger_time_of(state)
        if await self._repo.is_symbol_delisted(symbol):
            new = cancel_trade(state, reason="DELISTED", now_ms_value=now)
            await self._repo.update_trade(new)
            return new
        raw_bars = await self._repo.get_bars(
            symbol, trigger_time - 2 * BAR_MS, now - BAR_MS
        )
        bars = bars_from_mappings(raw_bars)
        quotes, next_funding, interval = self._funding_context(symbol)
        funding_rate = quotes[-1].funding_rate if quotes else None
        basis_pct = None
        if self._mark_store is not None:
            live = self._mark_store.get(symbol)
            if live is not None:
                basis_pct = live.basis_pct
        current = state
        for idx, bar in enumerate(bars):
            if current.status != "ARMED":
                break
            if bar.open_time < trigger_time:
                continue
            if bar.open_time + BAR_MS > now:
                break
            if (
                current.last_processed_bar is not None
                and bar.open_time <= current.last_processed_bar
            ):
                continue
            old_status = current.status
            current = process_b_bar(
                current,
                bar,
                taker_buy_3m=taker_buy_3m_at(bars, idx),
                now_ms_value=now,
                settings=settings,
                funding_rate=funding_rate,
                basis_pct=basis_pct,
            )
            notification = None
            if old_status == "ARMED" and current.status == "OPEN":
                notification = self._dump_confirm_notification(
                    current, settings, now
                )
            await self._repo.update_trade(current, notification)
            if current.status == "OPEN":
                break
        if current.status == "ARMED" and now >= (current.armed_until or 0):
            current = expire_armed_if_due(
                current, now_ms_value=now, reason="NO_CONFIRM"
            )
            await self._repo.update_trade(current)
        return current

    async def _process_open_trade(
        self, state: PaperTradeState, settings: Settings, now: int
    ) -> PaperTradeState:
        symbol = state.symbol
        if await self._repo.is_symbol_delisted(symbol):
            new = cancel_trade(state, reason="DELISTED", now_ms_value=now)
            await self._repo.update_trade(new)
            return new
        if state.opened_at is None or state.expires_at is None:
            return state
        raw_bars = await self._repo.get_bars(
            symbol,
            state.opened_at,
            state.expires_at + 2 * BAR_MS,
        )
        try:
            persisted = await self._repo.get_funding_quotes(
                symbol, state.opened_at, now
            )
            self._merge_quotes(symbol, persisted)
        except Exception:
            logger.warning(
                "Load funding quotes error",
                extra={"job": "paper", "context": {"symbol": symbol}},
            )
        bars = bars_from_mappings(raw_bars)
        quotes, next_funding, interval = self._funding_context(symbol)
        current = state
        saw_bar_after_expiry = False
        for bar in bars:
            if current.status != "OPEN":
                break
            if bar.open_time >= state.expires_at:
                saw_bar_after_expiry = True
                break
            if bar.open_time < state.opened_at:
                continue
            if bar.open_time + BAR_MS > now:
                break
            if (
                current.last_processed_bar is not None
                and bar.open_time <= current.last_processed_bar
            ):
                continue
            current = process_open_bar(
                current,
                bar,
                settings=settings,
                funding_quotes=quotes,
                next_funding_ms=next_funding,
                funding_interval_hours=interval,
            )
        if current.status == "OPEN" and (
            saw_bar_after_expiry
            or now >= state.expires_at + OPEN_EXPIRY_GRACE_MS
        ):
            current = cancel_trade(
                current, reason="MISSED_DATA", now_ms_value=now
            )
        if current is not state:
            await self._repo.update_trade(current)
        if current.status == "CLOSED" and (current.meta or {}).get("funding_incomplete"):
            logger.warning(
                "Funding quotes missing for settlement; marked funding_incomplete",
                extra={
                    "job": "paper",
                    "context": {
                        "symbol": symbol,
                        "trade_id": current.id,
                        "missing_times": (current.meta or {}).get(
                            "missing_funding_times"
                        ),
                    },
                },
            )
        return current

    async def process_open_trades(
        self, *, now_ms_value: int | None = None
    ) -> dict[str, int]:
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        trades = await self._repo.list_open_trades()
        summary = {"processed": 0, "opened": 0, "closed": 0, "expired": 0, "cancelled": 0}
        for state in trades:
            self._record_quote(state.symbol, now)
            if state.status == "ARMED":
                new = await self._process_armed(state, settings, now)
            else:
                new = await self._process_open_trade(state, settings, now)
            summary["processed"] += 1
            if state.status == "ARMED" and new.status == "OPEN":
                summary["opened"] += 1
            if new.status == "CLOSED":
                summary["closed"] += 1
            elif new.status == "EXPIRED" and state.status == "ARMED":
                summary["expired"] += 1
            elif new.status == "CANCELLED" and state.status == "OPEN":
                summary["cancelled"] += 1
        await self._flush_quotes(force=summary["closed"] > 0, now=now)
        return summary

    async def run_once(self, *, now_ms_value: int | None = None) -> dict[str, int]:
        created = await self.ensure_new_trades(now_ms_value=now_ms_value)
        processed = await self.process_open_trades(now_ms_value=now_ms_value)
        return {**created, **processed}

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Paper engine error", extra={"job": "paper"})
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
