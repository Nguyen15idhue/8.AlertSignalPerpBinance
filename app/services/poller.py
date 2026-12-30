"""Kline poller 3 tầng COLD/WARM/HOT + budget scheduler + backfill (P1-D).

- Chỉ nến 1m đã đóng mới vào DB/logic; nến đang chạy bỏ qua.
- Single-flight mỗi symbol; ưu tiên ARMED/OPEN > HOT > WARM > COLD.
- Poll thường limit=3 weight 1 (bucket prod); backfill limit=241 weight 2 bucket adhoc.
- Backfill không bao giờ phát signal/alert/paper; nến lỡ quá SIG_MAX_LATENCY_SEC
  không gọi callback signal (ghi missed_bars).
"""
from __future__ import annotations

import asyncio
import logging
import statistics
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.binance.ratelimit import Priority, RateLimitTimeout, parse_priority
from app.binance.rest import (
    ApiStateUnavailable,
    BinanceBlockedError,
    BinanceHttpError,
    BinanceNetworkError,
    BinanceRestClient,
)
from app.config import Settings
from app.models import CollectorState, Kline1m, PaperTrade, Signal, Symbol

logger = logging.getLogger(__name__)

BAR_MS = 60_000
TICKER_WEIGHT_PER_MIN = 40
MAX_HOT_SLOTS = 18
MAX_WARM_SLOTS = 30
SYMBOL_SYNC_INTERVAL_MS = 5_000


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_kline_row(row: Any) -> dict[str, Any] | None:
    """Parse 1 dòng klines Binance (mảng 12 phần tử) → dict; lỗi trả None."""
    if not isinstance(row, (list, tuple)) or len(row) < 11:
        return None
    try:
        open_time = int(row[0])
        return {
            "open_time": open_time,
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume_base": float(row[5]),
            "close_time": int(row[6]),
            "quote_volume": float(row[7]),
            "trades": int(float(row[8])),
            "taker_buy_base": float(row[9]),
            "taker_buy_quote": float(row[10]),
        }
    except (TypeError, ValueError, IndexError):
        return None


def filter_closed_bars(
    rows: list[Any], current_ms: int
) -> list[dict[str, Any]]:
    """Chỉ giữ nến đã đóng (open_time + 60s <= now), sắp xếp tăng dần, bỏ trùng."""
    bars: dict[int, dict[str, Any]] = {}
    for raw in rows:
        bar = parse_kline_row(raw)
        if bar is None:
            continue
        if bar["open_time"] + BAR_MS > current_ms:
            continue  # nến đang chạy
        bars[bar["open_time"]] = bar
    return [bars[key] for key in sorted(bars)]


def compute_tier_metrics(
    bars: list[dict[str, Any]], settings: Settings
) -> dict[str, float | None]:
    """Tính nhanh chg/vol 5m/15m từ nến đã đóng để phân tầng (không phải signal)."""
    if len(bars) < 6:
        return {
            "chg_5m_pct": None,
            "chg_15m_pct": None,
            "vol_ratio_5m": None,
            "vol_ratio_15m": None,
        }
    closes = [b["close"] for b in bars]
    qvs = [b["quote_volume"] for b in bars]

    def pct_change(lookback: int) -> float | None:
        if len(closes) <= lookback or closes[-lookback - 1] <= 0:
            return None
        return (closes[-1] / closes[-lookback - 1] - 1.0) * 100.0

    # Nền: các nến trước 5 nến gần nhất (tối thiểu 30, tối đa 60)
    base_slice = qvs[-65:-5] if len(qvs) > 65 else qvs[:-5]
    valid_base = [v for v in base_slice if v is not None]
    base = statistics.median(valid_base) if len(valid_base) >= 30 else None

    def vol_ratio(window: int) -> float | None:
        if base is None or base <= 0 or len(qvs) < window:
            return None
        return sum(qvs[-window:]) / (window * base)

    return {
        "chg_5m_pct": pct_change(5),
        "chg_15m_pct": pct_change(15),
        "vol_ratio_5m": vol_ratio(5),
        "vol_ratio_15m": vol_ratio(15),
    }


def classify_tier(
    metrics: Mapping[str, float | None],
    *,
    has_recent_signal: bool,
    has_open_or_armed_trade: bool,
    settings: Settings,
) -> str:
    """Phân tầng COLD/WARM/HOT theo §4.3; trade ARMED/OPEN luôn HOT."""
    if has_open_or_armed_trade:
        return "HOT"
    if has_recent_signal:
        return "HOT"
    chg5 = metrics.get("chg_5m_pct")
    vol5 = metrics.get("vol_ratio_5m")
    if (chg5 is not None and abs(chg5) >= 3.0) or (
        vol5 is not None and vol5 >= 6.0
    ):
        return "HOT"
    chg15 = metrics.get("chg_15m_pct")
    vol15 = metrics.get("vol_ratio_15m")
    if (
        chg15 is not None
        and abs(chg15) >= settings.warm_chg_15m_pct
    ) or (vol15 is not None and vol15 >= settings.warm_vol_15m_x):
        return "WARM"
    return "COLD"


def compute_slot_limits(active_symbols: int, settings: Settings) -> dict[str, int]:
    """Giới hạn slot WARM/HOT để weight production scheduled ≤ PROD budget."""
    budget = settings.prod_weight_budget_per_min
    remaining = max(0, budget - TICKER_WEIGHT_PER_MIN - max(0, active_symbols))
    max_hot = min(MAX_HOT_SLOTS, remaining // 12)
    remaining -= max_hot * 12
    max_warm = min(MAX_WARM_SLOTS, remaining // 4)
    return {"max_hot": max(0, max_hot), "max_warm": max(0, max_warm)}


def is_bar_late(
    bar_open_time: int, current_ms: int, max_latency_sec: int
) -> bool:
    trigger_time = bar_open_time + BAR_MS
    return (current_ms - trigger_time) > max_latency_sec * 1000


def phase_offset_sec(index: int, total: int) -> int:
    """Lệch pha COLD trong giây :02–:25, chia đều theo symbol."""
    if total <= 1:
        return 2
    span = 23  # 2..24 -> tối đa 25 nếu index cuối? dùng 2 + round(i*23/(n-1))
    return 2 + int(round(index * span / max(1, total - 1)))


@dataclass(slots=True)
class SymbolPollState:
    symbol: str
    tier: str = "COLD"
    last_closed_open_time: int | None = None
    backfill_done: bool = False
    last_poll_at: int | None = None
    next_due_ms: int = 0
    in_flight: bool = False


class KlineRepository(Protocol):
    async def list_active_states(self, extra_symbols: set[str]) -> list[SymbolPollState]: ...

    async def upsert_klines(self, symbol: str, bars: list[dict[str, Any]]) -> int: ...

    async def update_collector(
        self,
        symbol: str,
        *,
        tier: str | None = None,
        last_closed_open_time: int | None = None,
        last_poll_at: int | None = None,
        backfill_done: bool | None = None,
        note: str | None = None,
    ) -> None: ...

    async def get_recent_bars(self, symbol: str, limit: int = 80) -> list[dict[str, Any]]: ...

    async def get_armed_open_symbols(self) -> set[str]: ...

    async def get_recent_signal_symbols(self, since_ms: int) -> set[str]: ...

    async def get_outcome_pending_symbols(self) -> set[str]: ...


class SqlKlineRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_active_states(self, extra_symbols: set[str]) -> list[SymbolPollState]:
        async with self._session_factory() as session:
            conditions = [Symbol.in_universe.is_(True)]
            if extra_symbols:
                conditions.append(Symbol.symbol.in_(extra_symbols))
            symbols = (
                await session.execute(select(Symbol).where(or_(*conditions)))
            ).scalars().all()
            states = (
                await session.execute(select(CollectorState))
            ).scalars().all()
            state_map = {row.symbol: row for row in states}
            result: list[SymbolPollState] = []
            for sym in symbols:
                cs = state_map.get(sym.symbol)
                result.append(
                    SymbolPollState(
                        symbol=sym.symbol,
                        tier=cs.tier if cs else "COLD",
                        last_closed_open_time=cs.last_closed_open_time if cs else None,
                        backfill_done=bool(cs.backfill_done) if cs else False,
                        last_poll_at=cs.last_poll_at if cs else None,
                    )
                )
            return result

    async def upsert_klines(self, symbol: str, bars: list[dict[str, Any]]) -> int:
        if not bars:
            return 0
        values = [
            {
                "symbol": symbol,
                **{
                    "open_time": bar["open_time"],
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                    "volume_base": bar["volume_base"],
                    "quote_volume": bar["quote_volume"],
                    "trades": int(bar["trades"]),
                    "taker_buy_base": bar["taker_buy_base"],
                    "taker_buy_quote": bar["taker_buy_quote"],
                },
            }
            for bar in bars
        ]
        async with self._session_factory() as session:
            stmt = mysql_insert(Kline1m).values(values)
            stmt = stmt.on_duplicate_key_update(
                open=stmt.inserted.open,
                high=stmt.inserted.high,
                low=stmt.inserted.low,
                close=stmt.inserted.close,
                volume_base=stmt.inserted.volume_base,
                quote_volume=stmt.inserted.quote_volume,
                trades=stmt.inserted.trades,
                taker_buy_base=stmt.inserted.taker_buy_base,
                taker_buy_quote=stmt.inserted.taker_buy_quote,
            )
            await session.execute(stmt)
            await session.commit()
        return len(values)

    async def update_collector(
        self,
        symbol: str,
        *,
        tier: str | None = None,
        last_closed_open_time: int | None = None,
        last_poll_at: int | None = None,
        backfill_done: bool | None = None,
        note: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            row = await session.get(CollectorState, symbol)
            if row is None:
                row = CollectorState(symbol=symbol, tier=tier or "COLD")
                session.add(row)
            if tier is not None:
                row.tier = tier
            if last_closed_open_time is not None:
                if (
                    row.last_closed_open_time is None
                    or last_closed_open_time > row.last_closed_open_time
                ):
                    row.last_closed_open_time = last_closed_open_time
            if last_poll_at is not None:
                row.last_poll_at = last_poll_at
            if backfill_done is not None:
                row.backfill_done = backfill_done
            if note is not None:
                row.note = note[:255]
            await session.commit()

    async def get_recent_bars(self, symbol: str, limit: int = 80) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Kline1m)
                    .where(Kline1m.symbol == symbol)
                    .order_by(Kline1m.open_time.desc())
                    .limit(limit)
                )
            ).scalars().all()
            rows = list(reversed(rows))
            return [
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
                for row in rows
            ]

    async def get_armed_open_symbols(self) -> set[str]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(PaperTrade.symbol).where(
                        PaperTrade.status.in_(("ARMED", "OPEN"))
                    )
                )
            ).scalars().all()
            return set(rows)

    async def get_recent_signal_symbols(self, since_ms: int) -> set[str]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Signal.symbol).where(Signal.trigger_time >= since_ms)
                )
            ).scalars().all()
            return set(rows)

    async def get_outcome_pending_symbols(self) -> set[str]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Signal.symbol).where(Signal.outcome_status == "PENDING")
                )
            ).scalars().all()
            return set(rows)


class KlinePoller:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        gateway: BinanceRestClient,
        repository: KlineRepository,
        *,
        clock: Callable[[], int] | None = None,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
        on_closed_bars: Callable[[str, list[dict[str, Any]]], Awaitable[Any] | Any]
        | None = None,
        on_late_bars: Callable[[str, list[dict[str, Any]]], Awaitable[Any] | Any]
        | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._gateway = gateway
        self._repo = repository
        self._clock = clock or now_ms
        self._sleep = sleep or asyncio.sleep
        self._on_closed_bars = on_closed_bars
        self._on_late_bars = on_late_bars
        self.states: dict[str, SymbolPollState] = {}
        self._bars: dict[str, deque[dict[str, Any]]] = {}
        self._last_sync_ms = 0
        self._armed_open: set[str] = set()
        self._recent_signals: set[str] = set()
        self._extra_symbols: set[str] = set()
        self._backfill_queue: deque[str] = deque()
        self._backfill_queued: set[str] = set()
        self._backfill_inflight: set[str] = set()
        self.missed_bars_total = 0
        self.poll_count = 0
        self.backfill_count = 0
        self._skip_until_ms = 0
        self.last_loop_at_ms = self._clock()

    def enqueue_backfill(self, symbol: str) -> None:
        sym = symbol.upper()
        if sym in self._backfill_queued or sym in self._backfill_inflight:
            return
        self._backfill_queued.add(sym)
        self._backfill_queue.append(sym)

    def _initial_next_due(self, symbol: str, index: int, total: int, tier: str, current_ms: int) -> int:
        settings = self._settings_provider()
        if tier == "HOT":
            return current_ms
        if tier == "WARM":
            return current_ms + settings.poll_warm_sec * 1000
        offset = phase_offset_sec(index, total)
        minute_base = current_ms - current_ms % BAR_MS
        due = minute_base + offset * 1000
        if due <= current_ms:
            due += BAR_MS
        return due

    async def sync_states(self, *, force: bool = False) -> None:
        current = self._clock()
        if not force and current - self._last_sync_ms < SYMBOL_SYNC_INTERVAL_MS:
            return
        settings = self._settings_provider()
        self._armed_open = await self._repo.get_armed_open_symbols()
        pending = await self._repo.get_outcome_pending_symbols()
        self._recent_signals = await self._repo.get_recent_signal_symbols(
            current - settings.hot_ttl_min * 60_000
        )
        self._extra_symbols = self._armed_open | pending
        rows = await self._repo.list_active_states(self._extra_symbols)
        active_set = {row.symbol for row in rows}
        total = max(1, len(rows))
        for idx, row in enumerate(rows):
            existing = self.states.get(row.symbol)
            if existing is None:
                state = SymbolPollState(
                    symbol=row.symbol,
                    tier=row.tier,
                    last_closed_open_time=row.last_closed_open_time,
                    backfill_done=row.backfill_done,
                    last_poll_at=row.last_poll_at,
                    next_due_ms=self._initial_next_due(
                        row.symbol, idx, total, row.tier, current
                    ),
                )
                self.states[row.symbol] = state
                if not row.backfill_done:
                    self.enqueue_backfill(row.symbol)
                if row.symbol not in self._bars:
                    try:
                        bars = await self._repo.get_recent_bars(row.symbol, limit=250)
                    except Exception:
                        bars = []
                    self._bars[row.symbol] = deque(bars, maxlen=250)
            else:
                existing.last_closed_open_time = row.last_closed_open_time
                existing.last_poll_at = row.last_poll_at
                if not row.backfill_done and not existing.backfill_done:
                    existing.backfill_done = False
                    self.enqueue_backfill(row.symbol)
                else:
                    existing.backfill_done = row.backfill_done
        for sym in list(self.states):
            if sym not in active_set:
                del self.states[sym]
        self._last_sync_ms = current

    def _tier_for_symbol(
        self, symbol: str, current: int, slots: Mapping[str, int], counts: dict[str, int], settings: Settings
    ) -> str:
        is_urgent = symbol in self._armed_open
        if is_urgent:
            return "HOT"
        bars = list(self._bars.get(symbol, ()))
        metrics = compute_tier_metrics(bars, settings)
        desired = classify_tier(
            metrics,
            has_recent_signal=symbol in self._recent_signals,
            has_open_or_armed_trade=False,
            settings=settings,
        )
        if desired == "HOT":
            if counts["HOT"] < slots["max_hot"] or symbol in self._recent_signals:
                return "HOT"
            desired = "WARM"
        if desired == "WARM":
            if counts["WARM"] < slots["max_warm"]:
                return "WARM"
            return "COLD"
        return "COLD"

    def reconcile_tiers(self, current_ms: int | None = None) -> dict[str, str]:
        """Gán tier theo metrics + slot limits; trả map thay đổi tier."""
        settings = self._settings_provider()
        current = current_ms if current_ms is not None else self._clock()
        slots = compute_slot_limits(len(self.states), settings)
        counts = {"HOT": 0, "WARM": 0, "COLD": 0}
        # urgent (ARMED/OPEN) luôn HOT trước
        changes: dict[str, str] = {}
        ordered = sorted(
            self.states,
            key=lambda s: (
                0 if s in self._armed_open else 1,
                0 if s in self._recent_signals else 1,
                s,
            ),
        )
        for symbol in ordered:
            state = self.states[symbol]
            new_tier = self._tier_for_symbol(symbol, current, slots, counts, settings)
            counts[new_tier] = counts.get(new_tier, 0) + 1
            if new_tier != state.tier:
                state.tier = new_tier
                changes[symbol] = new_tier
                state.next_due_ms = self._initial_next_due(
                    symbol, 0, 1, new_tier, current
                )
        return changes

    async def _emit(
        self,
        callback: Callable[[str, list[dict[str, Any]]], Awaitable[Any] | Any] | None,
        symbol: str,
        bars: list[dict[str, Any]],
    ) -> None:
        if callback is None or not bars:
            return
        try:
            result = callback(symbol, bars)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.exception(
                "Poller callback failed",
                extra={"job": "poller", "context": {"symbol": symbol}},
            )

    async def poll_symbol(self, symbol: str, *, now: int | None = None) -> list[dict[str, Any]]:
        settings = self._settings_provider()
        state = self.states.get(symbol)
        if state is None:
            return []
        if state.in_flight:
            return []
        state.in_flight = True
        current = now if now is not None else self._clock()
        is_urgent = symbol in self._armed_open
        priority = (
            Priority.ARMED_OPEN
            if is_urgent
            else parse_priority(state.tier if state.tier in ("HOT", "WARM") else "COLD")
        )
        timeout = 0.5 if is_urgent else 0.05
        accepted: list[dict[str, Any]] = []
        try:
            try:
                rows = await self._gateway.get_klines(
                    symbol,
                    interval="1m",
                    limit=3,
                    priority=priority,
                    bucket="prod",
                    timeout=timeout,
                )
            except RateLimitTimeout:
                if not is_urgent:
                    raise
                # ARMED/OPEN không bị hạ tầng: khi prod cạn thử reserve.
                rows = await self._gateway.get_klines(
                    symbol,
                    interval="1m",
                    limit=3,
                    priority=priority,
                    bucket="reserve",
                    timeout=timeout,
                )
            closed = filter_closed_bars(rows, current)
            if not closed:
                return []
            await self._repo.upsert_klines(symbol, closed)
            last_known = state.last_closed_open_time
            new_bars = [
                bar
                for bar in closed
                if last_known is None or bar["open_time"] > last_known
            ]
            latest = max(bar["open_time"] for bar in closed)
            state.last_closed_open_time = (
                latest if last_known is None else max(last_known, latest)
            )
            state.last_poll_at = current
            cache = self._bars.setdefault(symbol, deque(maxlen=250))
            for bar in closed:
                if not cache or cache[-1]["open_time"] < bar["open_time"]:
                    cache.append(bar)
                elif cache[-1]["open_time"] == bar["open_time"]:
                    cache[-1] = bar
            await self._repo.update_collector(
                symbol,
                tier=state.tier,
                last_closed_open_time=state.last_closed_open_time,
                last_poll_at=current,
            )
            late: list[dict[str, Any]] = []
            for bar in new_bars:
                if is_bar_late(bar["open_time"], current, settings.sig_max_latency_sec):
                    late.append(bar)
                else:
                    accepted.append(bar)
            self.poll_count += 1
            if late:
                self.missed_bars_total += len(late)
                logger.info(
                    "Missed closed bars (late)",
                    extra={
                        "job": "poller",
                        "context": {
                            "symbol": symbol,
                            "bars": [b["open_time"] for b in late],
                            "reason": "DOWNTIME",
                        },
                    },
                )
                await self._emit(self._on_late_bars, symbol, late)
            if accepted:
                await self._emit(self._on_closed_bars, symbol, accepted)
            return accepted
        except BinanceBlockedError as exc:
            # Dừng cả vòng poll tới hết hạn ban, tránh 300 symbol gọi DB/log liên tục.
            self._skip_until_ms = max(self._skip_until_ms, exc.blocked_until_ms)
            logger.warning(
                "Poller skip do Binance block",
                extra={
                    "job": "poller",
                    "context": {
                        "symbol": symbol,
                        "reason": exc.reason,
                        "remaining_ms": exc.remaining_ms,
                    },
                },
            )
            state.next_due_ms = max(current + 1000, exc.blocked_until_ms)
            return []
        except (RateLimitTimeout, ApiStateUnavailable) as exc:
            logger.warning(
                "Poller skip do rate limit/state",
                extra={
                    "job": "poller",
                    "context": {"symbol": symbol, "error": type(exc).__name__},
                },
            )
            state.next_due_ms = current + 1000
            return []
        except (BinanceHttpError, BinanceNetworkError) as exc:
            logger.warning(
                "Poller REST error",
                extra={
                    "job": "poller",
                    "context": {"symbol": symbol, "error": str(exc)[:150]},
                },
            )
            state.next_due_ms = current + 1000
            return []
        except Exception as exc:
            logger.exception(
                "Poller unexpected error",
                extra={"job": "poller", "context": {"symbol": symbol}},
            )
            state.next_due_ms = current + 1000
            return []
        finally:
            state.in_flight = False

    async def process_backfill_once(self) -> bool:
        if not self._backfill_queue:
            return False
        symbol = self._backfill_queue[0]
        self._backfill_inflight.add(symbol)
        settings = self._settings_provider()
        try:
            rows = await self._gateway.get_klines(
                symbol,
                interval="1m",
                limit=settings.backfill_minutes + 1,
                priority=Priority.BACKFILL,
                bucket="adhoc",
                timeout=0.5,
            )
            closed = filter_closed_bars(rows, self._clock())
            # lấy đúng BACKFILL_MINUTES nến đã đóng gần nhất
            closed = closed[-settings.backfill_minutes :]
            if not closed:
                # Không đánh dấu done giả; xoay vòng để retry sau.
                self._rotate_backfill_head()
                return False
            closed = closed[-settings.backfill_minutes :]
            await self._repo.upsert_klines(symbol, closed)
            latest = max(bar["open_time"] for bar in closed)
            self._bars[symbol] = deque(closed, maxlen=250)
            state = self.states.get(symbol)
            if state is not None:
                state.last_closed_open_time = latest
                state.backfill_done = True
            await self._repo.update_collector(
                symbol,
                last_closed_open_time=latest,
                backfill_done=True,
            )
            self._backfill_queue.popleft()
            self._backfill_queued.discard(symbol)
            self.backfill_count += 1
            return True
        except BinanceBlockedError as exc:
            self._skip_until_ms = max(self._skip_until_ms, exc.blocked_until_ms)
            logger.info(
                "Backfill deferred (blocked)",
                extra={
                    "job": "poller",
                    "context": {"symbol": symbol, "remaining_ms": exc.remaining_ms},
                },
            )
            return False
        except (RateLimitTimeout, ApiStateUnavailable) as exc:
            logger.info(
                "Backfill deferred (rate limit/state)",
                extra={
                    "job": "poller",
                    "context": {"symbol": symbol, "error": type(exc).__name__},
                },
            )
            return False
        except BinanceHttpError as exc:
            # Symbol lỗi vĩnh viễn (vd delist/400): bỏ khỏi queue, ghi note, tránh kẹt.
            self._backfill_queue.popleft()
            self._backfill_queued.discard(symbol)
            await self._repo.update_collector(
                symbol, note=f"backfill_failed:{exc.status_code}"
            )
            logger.warning(
                "Backfill bỏ qua symbol lỗi HTTP",
                extra={
                    "job": "poller",
                    "context": {"symbol": symbol, "status": exc.status_code},
                },
            )
            return False
        except BinanceNetworkError as exc:
            self._rotate_backfill_head()
            logger.warning(
                "Backfill network error (xoay vòng queue)",
                extra={
                    "job": "poller",
                    "context": {"symbol": symbol, "error": str(exc)[:150]},
                },
            )
            return False
        except Exception:
            self._rotate_backfill_head()
            logger.exception(
                "Backfill unexpected error",
                extra={"job": "poller", "context": {"symbol": symbol}},
            )
            return False
        finally:
            self._backfill_inflight.discard(symbol)

    def _rotate_backfill_head(self) -> None:
        if self._backfill_queue:
            item = self._backfill_queue.popleft()
            self._backfill_queue.append(item)

    async def run_backfill_worker(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                if self._backfill_queue:
                    if self._clock() < self._skip_until_ms:
                        await self._sleep(1.0)
                        continue
                    ok = await self.process_backfill_once()
                    # throttle 1–2 req/s theo §4.2/§4.3
                    await self._sleep(0.6 if ok else 1.0)
                else:
                    await self._sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Backfill worker crashed unexpectedly", extra={"job": "poller"}
                )
                await self._sleep(1.0)

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                current = self._clock()
                self.last_loop_at_ms = current
                if current < self._skip_until_ms:
                    await self._sleep(0.5)
                    continue
                await self.sync_states()
                self.reconcile_tiers(current)
                due = [
                    state
                    for state in self.states.values()
                    if state.next_due_ms <= current and not state.in_flight
                ]
                due.sort(
                    key=lambda s: (
                        0
                        if s.symbol in self._armed_open
                        else (
                            1
                            if s.tier == "HOT"
                            else (2 if s.tier == "WARM" else 3)
                        ),
                        s.next_due_ms,
                        s.symbol,
                    )
                )
                for state in due:
                    if stop_event.is_set():
                        break
                    await self.poll_symbol(state.symbol, now=current)
                    interval = (
                        self._settings_provider().poll_hot_sec
                        if state.tier == "HOT"
                        else (
                            self._settings_provider().poll_warm_sec
                            if state.tier == "WARM"
                            else self._settings_provider().poll_cold_sec
                        )
                    )
                    state.next_due_ms = self._clock() + interval * 1000
                    if state.tier == "COLD":
                        # giữ lệch pha :02–:25 sau nến đóng
                        base = self._clock() - self._clock() % BAR_MS
                        idx = sum(ord(ch) for ch in state.symbol) % 24
                        next_cold = base + phase_offset_sec(idx, 24) * 1000
                        if next_cold <= self._clock():
                            next_cold += BAR_MS
                        state.next_due_ms = next_cold
                await self._sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Poller loop crashed unexpectedly", extra={"job": "poller"}
                )
                await self._sleep(1.0)

    def clear(self) -> None:
        self.states.clear()
        self._bars.clear()
        self._backfill_queue.clear()
        self._backfill_queued.clear()
        self._backfill_inflight.clear()
