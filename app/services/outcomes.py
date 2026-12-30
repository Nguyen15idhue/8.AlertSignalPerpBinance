"""Outcome tracker 120 phút sau tín hiệu (P3-A).

Quy tắc cứng:
- Chỉ dùng nến SAU nến kích hoạt: open_time trong [trigger_time, trigger_time + 120'].
- Không dùng high/low của nến trigger.
- Hết horizon 120' là chốt; đủ 120 nến sau trigger + buffer 2' → DONE,
  nếu sau 240' từ trigger vẫn thiếu nến → INCOMPLETE (label NULL).
- trough chỉ lấy low các nến SAU nến đỉnh; peak ở nến cuối → trough NULL, max_dd=0.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import Kline1m, Signal

logger = logging.getLogger(__name__)

BAR_MS = 60_000
HORIZON_MIN = 120
HORIZON_MS = HORIZON_MIN * BAR_MS
DONE_BUFFER_MS = 2 * BAR_MS
INCOMPLETE_AFTER_MS = 240 * BAR_MS
RETURN_MARKS = (5, 15, 30, 60, 120)


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class OutcomeResult:
    status: str  # PENDING | DONE | INCOMPLETE
    peak_price: float | None = None
    peak_at: int | None = None
    peak_pct: float | None = None
    trough_price: float | None = None
    trough_at: int | None = None
    max_dd_from_peak_pct: float | None = None
    trough_vs_trigger_pct: float | None = None
    time_to_peak_min: int | None = None
    time_to_trough_min: int | None = None
    pump_duration_min: int | None = None
    dump_duration_min: int | None = None
    ret_5m_pct: float | None = None
    ret_15m_pct: float | None = None
    ret_30m_pct: float | None = None
    ret_60m_pct: float | None = None
    ret_120m_pct: float | None = None
    label: str | None = None
    outcome_evaluated_at: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_label(
    *,
    max_up_pct: float | None,
    max_dd_from_peak_pct: float | None,
    trough_vs_trigger_pct: float | None,
    up_pct: float = 5.0,
    dump_pct: float = 5.0,
    dump_below_entry_pct: float = 2.0,
) -> str:
    did_up = max_up_pct is not None and max_up_pct >= up_pct
    did_dump = (
        max_dd_from_peak_pct is not None
        and trough_vs_trigger_pct is not None
        and max_dd_from_peak_pct <= -abs(dump_pct)
        and trough_vs_trigger_pct <= -abs(dump_below_entry_pct)
    )
    if did_dump and not did_up:
        return "XA"
    if did_up and not did_dump:
        return "BAY_TIEP"
    if did_dump and did_up:
        return "VUA_LEN_VUA_XA"
    return "DI_NGANG"


def _f(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _bar_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        open_time = _f(raw.get("open_time"))
        high = _f(raw.get("high"))
        low = _f(raw.get("low"))
        close = _f(raw.get("close"))
    elif isinstance(raw, (list, tuple)) and len(raw) >= 5:
        open_time = _f(raw[0])
        high = _f(raw[2])
        low = _f(raw[3])
        close = _f(raw[4])
    else:
        return None
    if open_time is None or high is None or low is None or close is None:
        return None
    return {
        "open_time": int(open_time),
        "high": high,
        "low": low,
        "close": close,
    }


def _window_bars(
    bars: Sequence[Any], trigger_time: int
) -> list[dict[str, Any]]:
    """Chỉ giữ nến t+1..t+120 (open_time trong [trigger, trigger+120')), sắp xếp."""
    by_time: dict[int, dict[str, Any]] = {}
    end = trigger_time + HORIZON_MS
    for raw in bars:
        bar = _bar_dict(raw)
        if bar is None:
            continue
        if trigger_time <= bar["open_time"] < end:
            by_time[bar["open_time"]] = bar
    return [by_time[key] for key in sorted(by_time)]


def evaluate_outcome(
    bars: Sequence[Any],
    *,
    trigger_time: int,
    trigger_price: float,
    leg_start_at: int | None,
    now_ms_value: int,
    up_pct: float = 5.0,
    dump_pct: float = 5.0,
    dump_below_entry_pct: float = 2.0,
) -> OutcomeResult:
    window = _window_bars(bars, trigger_time)
    by_time = {bar["open_time"]: bar for bar in window}
    complete = len(window) >= HORIZON_MIN

    result = OutcomeResult(status="PENDING", outcome_evaluated_at=now_ms_value)

    def _pct(value: float, base: float) -> float | None:
        return (value / base - 1.0) * 100.0 if base > 0 else None

    if window:
        peak_bar = max(window, key=lambda b: b["high"])  # max với tie chọn đầu? xử lý dưới
        peak_high = max(b["high"] for b in window)
        peak_bar = next(b for b in window if b["high"] == peak_high)
        peak_price = peak_high
        peak_at = peak_bar["open_time"] + BAR_MS
        result.peak_price = peak_price
        result.peak_at = peak_at
        result.peak_pct = _pct(peak_price, trigger_price)
        if leg_start_at is not None:
            result.pump_duration_min = int(round((peak_at - leg_start_at) / BAR_MS))
        result.time_to_peak_min = int(round((peak_at - trigger_time) / BAR_MS))

        peak_idx = window.index(peak_bar)
        after_peak = window[peak_idx + 1 :]
        if after_peak:
            trough_low = min(b["low"] for b in after_peak)
            trough_bar = next(b for b in after_peak if b["low"] == trough_low)
            trough_price = trough_low
            trough_at = trough_bar["open_time"] + BAR_MS
            result.trough_price = trough_price
            result.trough_at = trough_at
            result.max_dd_from_peak_pct = _pct(trough_price, peak_price)
            result.trough_vs_trigger_pct = _pct(trough_price, trigger_price)
            result.time_to_trough_min = int(
                round((trough_at - trigger_time) / BAR_MS)
            )
            result.dump_duration_min = int(round((trough_at - peak_at) / BAR_MS))
        else:
            # Peak ở nến cuối (hoặc chưa có nến sau): không suy ra xả
            result.trough_price = None
            result.trough_at = None
            result.max_dd_from_peak_pct = 0.0
            result.trough_vs_trigger_pct = None
            result.time_to_trough_min = None
            result.dump_duration_min = None

        # Returns tại close[t+k]: nến có open_time = trigger_time + (k-1)*60s
        return_fields = {}
        for k in RETURN_MARKS:
            target_open = trigger_time + (k - 1) * BAR_MS
            bar = by_time.get(target_open)
            return_fields[f"ret_{k}m_pct"] = (
                _pct(bar["close"], trigger_price) if bar is not None else None
            )
        for key, value in return_fields.items():
            setattr(result, key, value)

    if now_ms_value >= trigger_time + INCOMPLETE_AFTER_MS:
        # Hết hạn 240' là chốt: không cho dữ liệu bù muộn biến thành DONE sau deadline.
        result.status = "INCOMPLETE"
        result.label = None
        result.outcome_evaluated_at = now_ms_value
        return result
    if complete and now_ms_value >= trigger_time + HORIZON_MS + DONE_BUFFER_MS:
        result.status = "DONE"
        result.label = compute_label(
            max_up_pct=result.peak_pct,
            max_dd_from_peak_pct=result.max_dd_from_peak_pct,
            trough_vs_trigger_pct=result.trough_vs_trigger_pct,
            up_pct=up_pct,
            dump_pct=dump_pct,
            dump_below_entry_pct=dump_below_entry_pct,
        )
        result.outcome_evaluated_at = now_ms_value
        return result
    result.status = "PENDING"
    result.label = None
    result.outcome_evaluated_at = now_ms_value
    return result


@dataclass(slots=True)
class OutcomeSignal:
    id: int
    symbol: str
    trigger_time: int
    trigger_price: float
    leg_start_at: int | None
    outcome_status: str


class OutcomeRepository(Protocol):
    async def list_pending_signals(self) -> list[OutcomeSignal]: ...

    async def get_window_bars(self, symbol: str, trigger_time: int) -> list[dict[str, Any]]: ...

    async def update_outcome(self, signal_id: int, result: OutcomeResult) -> None: ...

    async def list_done_signals(self) -> list[OutcomeSignal]: ...

    async def update_label(self, signal_id: int, label: str) -> None: ...

    async def get_outcome_metrics(self, signal_id: int) -> dict[str, Any] | None: ...


class SqlOutcomeRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_pending_signals(self) -> list[OutcomeSignal]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Signal).where(Signal.outcome_status == "PENDING")
                )
            ).scalars().all()
            return [
                OutcomeSignal(
                    id=int(r.id),
                    symbol=r.symbol,
                    trigger_time=r.trigger_time,
                    trigger_price=r.trigger_price,
                    leg_start_at=r.leg_start_at,
                    outcome_status=str(r.outcome_status),
                )
                for r in rows
            ]

    async def get_window_bars(self, symbol: str, trigger_time: int) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Kline1m)
                    .where(
                        Kline1m.symbol == symbol,
                        Kline1m.open_time >= trigger_time,
                        Kline1m.open_time < trigger_time + HORIZON_MS,
                    )
                    .order_by(Kline1m.open_time.asc())
                )
            ).scalars().all()
            return [
                {
                    "open_time": r.open_time,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                }
                for r in rows
            ]

    async def update_outcome(self, signal_id: int, result: OutcomeResult) -> None:
        async with self._session_factory() as session:
            row = await session.get(Signal, signal_id)
            if row is None:
                return
            row.outcome_status = result.status  # type: ignore[assignment]
            row.peak_price = result.peak_price
            row.peak_at = result.peak_at
            row.peak_pct = result.peak_pct
            row.trough_price = result.trough_price
            row.trough_at = result.trough_at
            row.max_dd_from_peak_pct = result.max_dd_from_peak_pct
            row.trough_vs_trigger_pct = result.trough_vs_trigger_pct
            row.time_to_peak_min = result.time_to_peak_min
            row.time_to_trough_min = result.time_to_trough_min
            row.pump_duration_min = result.pump_duration_min
            row.dump_duration_min = result.dump_duration_min
            row.ret_5m_pct = result.ret_5m_pct
            row.ret_15m_pct = result.ret_15m_pct
            row.ret_30m_pct = result.ret_30m_pct
            row.ret_60m_pct = result.ret_60m_pct
            row.ret_120m_pct = result.ret_120m_pct
            row.label = result.label  # type: ignore[assignment]
            row.outcome_evaluated_at = result.outcome_evaluated_at
            await session.commit()

    async def list_done_signals(self) -> list[OutcomeSignal]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Signal).where(Signal.outcome_status == "DONE")
                )
            ).scalars().all()
            return [
                OutcomeSignal(
                    id=int(r.id),
                    symbol=r.symbol,
                    trigger_time=r.trigger_time,
                    trigger_price=r.trigger_price,
                    leg_start_at=r.leg_start_at,
                    outcome_status=str(r.outcome_status),
                )
                for r in rows
            ]

    async def update_label(self, signal_id: int, label: str) -> None:
        async with self._session_factory() as session:
            row = await session.get(Signal, signal_id)
            if row is not None:
                row.label = label  # type: ignore[assignment]
                await session.commit()

    async def get_outcome_metrics(self, signal_id: int) -> dict[str, Any] | None:
        async with self._session_factory() as session:
            row = await session.get(Signal, signal_id)
            if row is None or str(row.outcome_status) != "DONE":
                return None
            return {
                "peak_pct": row.peak_pct,
                "max_dd_from_peak_pct": row.max_dd_from_peak_pct,
                "trough_vs_trigger_pct": row.trough_vs_trigger_pct,
                "label": str(row.label) if row.label is not None else None,
            }


class OutcomeService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: OutcomeRepository,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._clock = clock or now_ms

    async def process_pending(self, *, now_ms_value: int | None = None) -> int:
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        pending = await self._repo.list_pending_signals()
        updated = 0
        for sig in pending:
            try:
                bars = await self._repo.get_window_bars(sig.symbol, sig.trigger_time)
                result = evaluate_outcome(
                    bars,
                    trigger_time=sig.trigger_time,
                    trigger_price=sig.trigger_price,
                    leg_start_at=sig.leg_start_at,
                    now_ms_value=now,
                    up_pct=settings.outcome_up_pct,
                    dump_pct=settings.outcome_dump_pct,
                    dump_below_entry_pct=settings.outcome_dump_below_entry_pct,
                )
                await self._repo.update_outcome(sig.id, result)
                updated += 1
            except Exception:
                logger.exception(
                    "Outcome evaluate error",
                    extra={"job": "outcome", "context": {"signal_id": sig.id}},
                )
        return updated

    async def recompute_labels(self) -> int:
        """Tính lại label cho signal DONE từ metrics thô; không đụng INCOMPLETE."""
        settings = self._settings_provider()
        done = await self._repo.list_done_signals()
        changed = 0
        for sig in done:
            # repository lấy metrics hiện có qua get_window? Cần metrics raw:
            # dùng repo method riêng nếu có, còn SQL sẽ đọc Signal; ở đây dùng
            # list_done_metrics optional.
            metrics = await self._get_metrics(sig.id)
            if metrics is None:
                continue
            label = compute_label(
                max_up_pct=metrics.get("peak_pct"),
                max_dd_from_peak_pct=metrics.get("max_dd_from_peak_pct"),
                trough_vs_trigger_pct=metrics.get("trough_vs_trigger_pct"),
                up_pct=settings.outcome_up_pct,
                dump_pct=settings.outcome_dump_pct,
                dump_below_entry_pct=settings.outcome_dump_below_entry_pct,
            )
            if metrics.get("label") != label:
                await self._repo.update_label(sig.id, label)
                changed += 1
        return changed

    async def _get_metrics(self, signal_id: int) -> dict[str, Any] | None:
        getter = getattr(self._repo, "get_outcome_metrics", None)
        if getter is None:
            return None
        return await getter(signal_id)
