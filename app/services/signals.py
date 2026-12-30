"""Signal engine PUMP v1 (P2-B): luật, cooldown, latency, cap, flags, near-miss.

- Chỉ đánh giá nến 1m đã đóng; trigger_time = open_time + 60_000 (close time).
- Tất định: cooldown so sánh trigger_time, không dùng now cho cooldown.
- Signal + notification PUMP cùng transaction; unique (symbol, trigger_time).
- Near-miss chỉ ghi nhận, không tạo signal/notification/paper/outcome.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.binance.ws import MarkPriceStore
from app.config import Settings
from app.models import Kline1m, Notification, Signal, SignalNearMiss, Symbol
from app.services.indicators import Indicators, compute_indicators

logger = logging.getLogger(__name__)

BAR_MS = 60_000
HOUR_MS = 3_600_000
CORE_CONDITIONS = ("chg_5m", "vol_ratio_5m", "taker_buy_5m", "qv_5m")


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class SymbolSnapshot:
    symbol: str
    in_universe: bool
    universe_reason: str | None
    market_cap_usd: float | None
    qv24_usd: float | None
    price_change_24h_pct: float | None
    base_asset: str | None = None


@dataclass(slots=True)
class SignalEvaluation:
    conditions: dict[str, bool]
    failed_conditions: list[str]
    core_pass_count: int
    core_total: int
    universe_allowed: bool
    ready: bool
    near_miss: bool

    @property
    def core_passed(self) -> bool:
        return self.core_pass_count >= self.core_total


@dataclass(slots=True)
class SignalCreate:
    symbol: str
    trigger_time: int
    detected_at: int
    trigger_price: float
    leg_start_at: int | None
    leg_duration_min: int | None
    base_low: float | None
    leg_gain_pct: float | None
    chg_1m_pct: float | None
    chg_5m_pct: float
    chg_15m_pct: float | None
    chg_1h_pct: float | None
    qv_5m: float
    vol_ratio_5m: float
    taker_buy_1m: float | None
    taker_buy_5m: float
    score: float
    market_cap_usd: float | None
    qv24_usd: float | None
    funding_rate: float | None
    basis_pct: float | None
    flags: dict[str, bool]
    alert_status: str


@dataclass(slots=True)
class NotificationDraft:
    kind: str
    dedupe_key_template: str
    chat_id: str
    text: str
    created_at: int
    expires_at: int | None = None


@dataclass(slots=True)
class NearMissCreate:
    symbol: str
    bar_open_time: int
    trigger_time: int
    score: float | None
    failed_conditions: list[str]
    metrics: dict[str, Any]
    created_at: int


def is_universe_allowed(
    snapshot: SymbolSnapshot, settings: Settings
) -> bool:
    if not snapshot.in_universe:
        return False
    if snapshot.universe_reason == "core":
        return True
    if (
        snapshot.universe_reason == "unknown_watch"
        and settings.use_oi_proxy_for_unknown
        and settings.alert_unknown_mcap
    ):
        return True
    return False


def evaluate_pump_conditions(
    ind: Indicators,
    settings: Settings,
    *,
    universe_allowed: bool,
) -> SignalEvaluation:
    """Hàm thuần đánh giá luật PUMP (chưa gồm cooldown/last_signal/unique)."""
    conditions: dict[str, bool] = {
        "chg_5m": ind.chg_5m is not None
        and ind.chg_5m >= settings.sig_chg_5m_min_pct / 100.0,
        "vol_ratio_5m": ind.vol_ratio_5m is not None
        and ind.vol_ratio_5m >= settings.sig_vol_ratio_5m_min,
        "taker_buy_5m": ind.taker_buy_5m is not None
        and ind.taker_buy_5m >= settings.sig_taker_buy_5m_min,
        "qv_5m": ind.qv_5m is not None
        and ind.qv_5m >= settings.sig_min_qv_5m_usd,
        "base_qv_1m": ind.base_qv_1m is not None and ind.base_qv_1m > 0,
        "leg_duration_min": ind.leg_duration_min is not None
        and ind.leg_duration_min <= settings.sig_max_leg_min,
        "leg_gain_pct": (
            settings.sig_min_leg_gain_pct <= 0
            or (
                ind.leg_gain_pct is not None
                and ind.leg_gain_pct >= settings.sig_min_leg_gain_pct / 100.0
            )
        ),
        "universe": bool(universe_allowed),
    }
    failed = [name for name, ok in conditions.items() if not ok]
    core_pass = sum(1 for name in CORE_CONDITIONS if conditions[name])
    ready = all(conditions.values())
    near_miss = (not ready) and universe_allowed and core_pass >= 3
    return SignalEvaluation(
        conditions=conditions,
        failed_conditions=failed,
        core_pass_count=core_pass,
        core_total=len(CORE_CONDITIONS),
        universe_allowed=universe_allowed,
        ready=ready,
        near_miss=near_miss,
    )


def build_flags(
    ind: Indicators,
    *,
    funding_rate: float | None,
    basis_pct: float | None,
    chg_24h_pct: float | None,
    market_cap_usd: float | None,
    settings: Settings,
) -> dict[str, bool]:
    funding_neg = False
    if funding_rate is not None and funding_rate <= settings.flag_funding_neg / 100.0:
        funding_neg = True
    if basis_pct is not None and basis_pct <= settings.flag_basis_neg:
        funding_neg = True
    extended = False
    if ind.chg_15m is not None and ind.chg_15m >= 0.15:
        extended = True
    if chg_24h_pct is not None and chg_24h_pct >= settings.sig_extended_24h_pct:
        extended = True
    return {
        "funding_neg": funding_neg,
        "extended": extended,
        "mcap_unknown": market_cap_usd is None,
    }


def _round_or_none(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(float(value), digits)


def signal_payload_from_indicators(
    *,
    symbol: str,
    bars_up_to_t: Sequence[Mapping[str, Any]],
    ind: Indicators,
    snapshot: SymbolSnapshot,
    settings: Settings,
    now_ms_value: int,
    funding_rate: float | None,
    basis_pct: float | None,
    chg_24h_pct: float | None,
    alert_status: str,
) -> SignalCreate:
    signal_bar = bars_up_to_t[-1]
    open_time = int(signal_bar["open_time"])
    trigger_time = open_time + BAR_MS
    flags = build_flags(
        ind,
        funding_rate=funding_rate,
        basis_pct=basis_pct,
        chg_24h_pct=chg_24h_pct,
        market_cap_usd=snapshot.market_cap_usd,
        settings=settings,
    )
    return SignalCreate(
        symbol=symbol,
        trigger_time=trigger_time,
        detected_at=now_ms_value,
        trigger_price=float(signal_bar["close"]),
        leg_start_at=ind.leg_start_at,
        leg_duration_min=(
            int(round(ind.leg_duration_min))
            if ind.leg_duration_min is not None
            else None
        ),
        base_low=_round_or_none(ind.base_low, 10),
        leg_gain_pct=_round_or_none(
            ind.leg_gain_pct * 100.0 if ind.leg_gain_pct is not None else None
        ),
        chg_1m_pct=_round_or_none(
            ind.chg_1m * 100.0 if ind.chg_1m is not None else None
        ),
        chg_5m_pct=round(float(ind.chg_5m or 0.0) * 100.0, 6),
        chg_15m_pct=_round_or_none(
            ind.chg_15m * 100.0 if ind.chg_15m is not None else None
        ),
        chg_1h_pct=_round_or_none(
            ind.chg_1h * 100.0 if ind.chg_1h is not None else None
        ),
        qv_5m=float(ind.qv_5m or 0.0),
        vol_ratio_5m=float(ind.vol_ratio_5m or 0.0),
        taker_buy_1m=_round_or_none(ind.taker_buy_1m),
        taker_buy_5m=float(ind.taker_buy_5m or 0.0),
        score=float(ind.score),
        market_cap_usd=snapshot.market_cap_usd,
        qv24_usd=snapshot.qv24_usd,
        funding_rate=funding_rate,
        basis_pct=basis_pct,
        flags=flags,
        alert_status=alert_status,
    )


class SignalRepository(Protocol):
    async def get_symbol(self, symbol: str) -> SymbolSnapshot | None: ...

    async def get_recent_bars(self, symbol: str, limit: int = 260) -> list[dict[str, Any]]: ...

    async def get_last_signal_time(self, symbol: str) -> int | None: ...

    async def signal_exists(self, symbol: str, trigger_time: int) -> bool: ...

    async def count_alert_slots(self, start_ms: int, end_ms: int) -> int: ...

    async def save_signal(
        self, signal: SignalCreate, notification: NotificationDraft | None
    ) -> int | None: ...

    async def save_near_miss(self, near_miss: NearMissCreate) -> bool: ...


class SqlSignalRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_symbol(self, symbol: str) -> SymbolSnapshot | None:
        async with self._session_factory() as session:
            row = await session.get(Symbol, symbol)
            if row is None:
                return None
            return SymbolSnapshot(
                symbol=row.symbol,
                in_universe=bool(row.in_universe),
                universe_reason=row.universe_reason,
                market_cap_usd=row.market_cap_usd,
                qv24_usd=row.qv24_usd,
                price_change_24h_pct=row.price_change_24h_pct,
                base_asset=row.base_asset,
            )

    async def get_recent_bars(self, symbol: str, limit: int = 260) -> list[dict[str, Any]]:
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

    async def get_last_signal_time(self, symbol: str) -> int | None:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(func.max(Signal.trigger_time)).where(Signal.symbol == symbol)
            )
            return int(value) if value is not None else None

    async def signal_exists(self, symbol: str, trigger_time: int) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(Signal)
                .where(
                    Signal.symbol == symbol,
                    Signal.trigger_time == trigger_time,
                )
            )
            return bool(value)

    async def count_alert_slots(self, start_ms: int, end_ms: int) -> int:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(Signal)
                .where(
                    Signal.alert_status.in_(("QUEUED", "SENT")),
                    Signal.trigger_time > start_ms,
                    Signal.trigger_time <= end_ms,
                )
            )
            return int(value or 0)

    async def save_signal(
        self, signal: SignalCreate, notification: NotificationDraft | None
    ) -> int | None:
        async with self._session_factory() as session:
            row = Signal(**asdict(signal))
            session.add(row)
            try:
                await session.flush()
            except IntegrityError:
                await session.rollback()
                return None
            if notification is not None:
                text = notification.text.replace(
                    "PUMP SIGNAL — ", f"PUMP SIGNAL #{row.id} — ", 1
                )
                dedupe_key = notification.dedupe_key_template.format(
                    signal_id=row.id
                )
                session.add(
                    Notification(
                        dedupe_key=dedupe_key,
                        kind=notification.kind,
                        signal_id=row.id,
                        chat_id=notification.chat_id,
                        text=text,
                        status="PENDING",
                        attempts=0,
                        next_attempt_at=None,
                        expires_at=notification.expires_at,
                        created_at=notification.created_at,
                    )
                )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            return int(row.id)

    async def save_near_miss(self, near_miss: NearMissCreate) -> bool:
        async with self._session_factory() as session:
            row = SignalNearMiss(**asdict(near_miss))
            session.add(row)
            try:
                await session.commit()
                return True
            except IntegrityError:
                await session.rollback()
                return False


def default_pump_message(signal: SignalCreate) -> str:
    return (
        f"PUMP {signal.symbol} @ {signal.trigger_price:.8g} "
        f"| 5m {signal.chg_5m_pct:+.2f}% | vol {signal.vol_ratio_5m:.1f}x "
        f"| taker {signal.taker_buy_5m * 100:.0f}% | score {signal.score:.0f}"
    )


class SignalEngine:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: SignalRepository,
        *,
        mark_store: MarkPriceStore | None = None,
        message_formatter: Callable[[SignalCreate], str] | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._mark_store = mark_store
        self._formatter = message_formatter or default_pump_message
        self._clock = clock or now_ms

    async def handle_closed_bars(
        self,
        symbol: str,
        new_bars: Sequence[Mapping[str, Any]],
        *,
        is_backfill: bool = False,
        now_ms_value: int | None = None,
        funding_rate: float | None = None,
        basis_pct: float | None = None,
        chg_24h_pct: float | None = None,
    ) -> list[dict[str, Any]]:
        """Được poller gọi khi có nến vừa đóng; chỉ xử lý nến thật (không backfill)."""
        if is_backfill or not new_bars:
            return []
        settings = self._settings_provider()
        current = now_ms_value if now_ms_value is not None else self._clock()
        history = await self._repo.get_recent_bars(symbol, limit=260)
        if not history:
            history = [dict(bar) for bar in new_bars]
        history = sorted(history, key=lambda b: int(b["open_time"]))
        results: list[dict[str, Any]] = []
        for new_bar in sorted(new_bars, key=lambda b: int(b["open_time"])):
            t_open = int(new_bar["open_time"])
            bars_up_to = [b for b in history if int(b["open_time"]) <= t_open]
            if not bars_up_to:
                bars_up_to = [dict(new_bar)]
            results.append(
                await self.evaluate_bar(
                    symbol,
                    bars_up_to,
                    now_ms_value=current,
                    funding_rate=funding_rate,
                    basis_pct=basis_pct,
                    chg_24h_pct=chg_24h_pct,
                )
            )
        return results

    async def evaluate_bar(
        self,
        symbol: str,
        bars_up_to_t: Sequence[Mapping[str, Any]],
        *,
        now_ms_value: int | None = None,
        funding_rate: float | None = None,
        basis_pct: float | None = None,
        chg_24h_pct: float | None = None,
    ) -> dict[str, Any]:
        settings = self._settings_provider()
        current = now_ms_value if now_ms_value is not None else self._clock()
        if not bars_up_to_t:
            return {"symbol": symbol, "signal": False, "reason": "no_bars"}
        last_bar = bars_up_to_t[-1]
        open_time = int(last_bar["open_time"])
        trigger_time = open_time + BAR_MS
        if current - trigger_time > settings.sig_max_latency_sec * 1000:
            logger.info(
                "Signal skipped: bar quá latency (missed_bars)",
                extra={
                    "job": "signals",
                    "context": {
                        "symbol": symbol,
                        "trigger_time": trigger_time,
                        "lag_s": (current - trigger_time) / 1000.0,
                    },
                },
            )
            return {"symbol": symbol, "signal": False, "reason": "LATENCY"}
        snapshot = await self._repo.get_symbol(symbol)
        if snapshot is None:
            return {"symbol": symbol, "signal": False, "reason": "NO_SYMBOL"}
        if await self._repo.signal_exists(symbol, trigger_time):
            return {"symbol": symbol, "signal": False, "reason": "DUPLICATE"}
        universe_allowed = is_universe_allowed(snapshot, settings)
        ind = compute_indicators(
            bars_up_to_t,
            lookback_bars=settings.sig_leg_lookback_min,
            base_band_pct=settings.sig_leg_base_band_pct,
        )
        evaluation = evaluate_pump_conditions(
            ind, settings, universe_allowed=universe_allowed
        )
        if not evaluation.universe_allowed:
            return {
                "symbol": symbol,
                "signal": False,
                "reason": "UNIVERSE",
                "failed_conditions": evaluation.failed_conditions,
            }

        # Thông tin mark/funding/basis từ WS nếu có
        if self._mark_store is not None:
            live = self._mark_store.get(symbol)
            if live is not None:
                if funding_rate is None:
                    funding_rate = live.funding_rate
                if basis_pct is None:
                    basis_pct = live.basis_pct
        if chg_24h_pct is None:
            chg_24h_pct = snapshot.price_change_24h_pct

        failed = list(evaluation.failed_conditions)
        last_signal_time = await self._repo.get_last_signal_time(symbol)
        cooldown_ok = True
        new_leg_ok = True
        if last_signal_time is not None:
            if trigger_time - last_signal_time < settings.sig_cooldown_min * BAR_MS:
                cooldown_ok = False
                failed.append("cooldown")
            if (
                settings.sig_require_new_leg
                and ind.leg_start_at is not None
                and ind.leg_start_at < last_signal_time
            ):
                new_leg_ok = False
                failed.append("new_leg")
        signal_ready = evaluation.ready and cooldown_ok and new_leg_ok

        if not signal_ready:
            eligibility_fail = any(
                c in failed
                for c in (
                    "chg_5m",
                    "vol_ratio_5m",
                    "taker_buy_5m",
                    "qv_5m",
                    "base_qv_1m",
                    "leg_duration_min",
                    "leg_gain_pct",
                )
            )
            if evaluation.near_miss and eligibility_fail:
                near_miss = NearMissCreate(
                    symbol=symbol,
                    bar_open_time=open_time,
                    trigger_time=trigger_time,
                    score=ind.score,
                    failed_conditions=sorted(set(failed)),
                    metrics={
                        "chg_1m": ind.chg_1m,
                        "chg_5m": ind.chg_5m,
                        "chg_15m": ind.chg_15m,
                        "chg_1h": ind.chg_1h,
                        "qv_5m": ind.qv_5m,
                        "base_qv_1m": ind.base_qv_1m,
                        "vol_ratio_5m": ind.vol_ratio_5m,
                        "taker_buy_1m": ind.taker_buy_1m,
                        "taker_buy_3m": ind.taker_buy_3m,
                        "taker_buy_5m": ind.taker_buy_5m,
                        "high_5m": ind.high_5m,
                        "base_low": ind.base_low,
                        "leg_start_at": ind.leg_start_at,
                        "leg_duration_min": ind.leg_duration_min,
                        "leg_gain_pct": ind.leg_gain_pct,
                        "score": ind.score,
                    },
                    created_at=current,
                )
                saved = await self._repo.save_near_miss(near_miss)
                return {
                    "symbol": symbol,
                    "signal": False,
                    "reason": "NEAR_MISS" if saved else "NEAR_MISS_DUP",
                    "failed_conditions": near_miss.failed_conditions,
                }
            return {
                "symbol": symbol,
                "signal": False,
                "reason": "CONDITIONS",
                "failed_conditions": failed,
            }

        # Đủ luật + cooldown + leg mới → tạo signal/notification

        alert_status = "NONE"
        notification: NotificationDraft | None = None
        if (
            settings.sig_min_score_to_alert > 0
            and ind.score < settings.sig_min_score_to_alert
        ):
            alert_status = "NONE"
        elif not settings.tg_notify_pump:
            alert_status = "NONE"
        else:
            slot_count = await self._repo.count_alert_slots(
                trigger_time - HOUR_MS, trigger_time
            )
            if slot_count >= settings.sig_max_alerts_per_hour:
                alert_status = "SUPPRESSED_CAP"
            else:
                alert_status = "QUEUED"

        signal = signal_payload_from_indicators(
            symbol=symbol,
            bars_up_to_t=bars_up_to_t,
            ind=ind,
            snapshot=snapshot,
            settings=settings,
            now_ms_value=current,
            funding_rate=funding_rate,
            basis_pct=basis_pct,
            chg_24h_pct=chg_24h_pct,
            alert_status=alert_status,
        )
        if alert_status == "QUEUED":
            text = self._formatter(signal)
            notification = NotificationDraft(
                kind="PUMP",
                dedupe_key_template="PUMP:{signal_id}",
                chat_id=settings.telegram_chat_id,
                text=text,
                created_at=current,
                expires_at=current + settings.tg_alert_ttl_sec * 1000,
            )
        signal_id = await self._repo.save_signal(signal, notification)
        if signal_id is None:
            return {"symbol": symbol, "signal": False, "reason": "DUPLICATE"}
        if alert_status == "QUEUED":
            logger.info(
                "PUMP signal created",
                extra={
                    "job": "signals",
                    "context": {
                        "symbol": symbol,
                        "signal_id": signal_id,
                        "trigger_time": trigger_time,
                        "score": ind.score,
                    },
                },
            )
        return {
            "symbol": symbol,
            "signal": True,
            "signal_id": signal_id,
            "trigger_time": trigger_time,
            "alert_status": alert_status,
            "score": ind.score,
        }
