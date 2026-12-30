"""Housekeeping & cảnh báo vận hành hệ thống (P4).

- Retention: xoá `klines_1m` cũ (45–60 ngày) và `signal_near_misses` cũ (30 ngày) theo batch.
- Heartbeat: ghi `job_runs` cho housekeeping; healthz đọc jobs/tasks.
- SystemHealthMonitor: log cảnh báo khi WS chết >5', queue Telegram kẹt, REST đang bị ban
  429/418, cache BAPI >24h; tùy chọn gửi Telegram kind SYSTEM (TG_NOTIFY_SYSTEM=true)
  với dedupe chống spam, không ảnh hưởng alert/paper/outcome.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import (
    ExternalSnapshot,
    JobRun,
    Notification,
    SignalAnalysis,
    SignalNearMiss,
    TokenInfoCache,
)

logger = logging.getLogger(__name__)

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
VN_OFFSET_MS = 7 * HOUR_MS
KLINES_DELETE_BATCH = 5000
SYSTEM_TTL_MS = 600_000


def now_ms() -> int:
    return int(time.time() * 1000)


def vn_time_str(ms_value: int) -> str:
    dt = datetime.fromtimestamp((int(ms_value) + VN_OFFSET_MS) / 1000.0, tz=timezone.utc)
    return dt.strftime("%H:%M:%S %d/%m/%Y")


def retention_cutoffs(now_ms_value: int, settings: Settings) -> tuple[int, int]:
    klines_cutoff = int(now_ms_value) - settings.klines_retention_days * DAY_MS
    near_miss_cutoff = int(now_ms_value) - settings.near_miss_retention_days * DAY_MS
    return klines_cutoff, near_miss_cutoff


class HousekeepingRepository(Protocol):
    async def delete_klines_before(self, cutoff_ms: int) -> int: ...

    async def delete_near_misses_before(self, cutoff_ms: int) -> int: ...

    async def delete_external_before(self, cutoff_ms: int) -> int: ...

    async def record_job(
        self,
        job: str,
        *,
        ok: bool,
        error: str | None = None,
        meta: Mapping[str, Any] | None = None,
        now_ms_value: int,
    ) -> None: ...

    async def list_job_runs(self) -> list[dict[str, Any]]: ...

    async def count_stuck_notifications(
        self, now_ms_value: int, older_than_ms: int
    ) -> tuple[int, int | None]: ...

    async def get_bapi_last_ok_at(self) -> int | None: ...

    async def enqueue_system_notification(
        self,
        *,
        dedupe_key: str,
        chat_id: str,
        text: str,
        expires_at: int,
        created_at: int,
    ) -> bool: ...


class SqlHousekeepingRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def delete_klines_before(self, cutoff_ms: int) -> int:
        total = 0
        async with self._session_factory() as session:
            for _ in range(200):
                result = await session.execute(
                    text(
                        "DELETE FROM klines_1m WHERE open_time < :cutoff LIMIT :batch"
                    ),
                    {"cutoff": int(cutoff_ms), "batch": KLINES_DELETE_BATCH},
                )
                deleted = int(result.rowcount or 0)
                if deleted:
                    await session.commit()
                    total += deleted
                if deleted < KLINES_DELETE_BATCH:
                    break
        return total

    async def delete_near_misses_before(self, cutoff_ms: int) -> int:
        total = 0
        async with self._session_factory() as session:
            for _ in range(200):
                result = await session.execute(
                    text(
                        "DELETE FROM signal_near_misses WHERE trigger_time < :cutoff LIMIT :batch"
                    ),
                    {"cutoff": int(cutoff_ms), "batch": KLINES_DELETE_BATCH},
                )
                deleted = int(result.rowcount or 0)
                if deleted:
                    await session.commit()
                    total += deleted
                if deleted < KLINES_DELETE_BATCH:
                    break
        return total

    async def delete_external_before(self, cutoff_ms: int) -> int:
        total = 0
        async with self._session_factory() as session:
            r1 = await session.execute(
                delete(ExternalSnapshot).where(ExternalSnapshot.fetched_at < cutoff_ms)
            )
            r2 = await session.execute(
                delete(SignalAnalysis).where(SignalAnalysis.created_at < cutoff_ms)
            )
            total = int(r1.rowcount or 0) + int(r2.rowcount or 0)
            await session.commit()
        return total

    async def record_job(
        self,
        job: str,
        *,
        ok: bool,
        error: str | None = None,
        meta: Mapping[str, Any] | None = None,
        now_ms_value: int,
    ) -> None:
        async with self._session_factory() as session:
            row = await session.get(JobRun, job)
            if row is None:
                row = JobRun(job=job, last_ok_at=None, last_error=None, meta=None)
                session.add(row)
            if ok:
                row.last_ok_at = int(now_ms_value)
                row.last_error = None
            else:
                row.last_error = (error or "error")[:500]
            if meta is not None:
                row.meta = dict(meta)
            await session.commit()

    async def list_job_runs(self) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(select(JobRun).order_by(JobRun.job.asc()))
            ).scalars().all()
            return [
                {
                    "job": r.job,
                    "last_ok_at": r.last_ok_at,
                    "last_error": r.last_error,
                    "meta": r.meta or {},
                }
                for r in rows
            ]

    async def count_stuck_notifications(
        self, now_ms_value: int, older_than_ms: int
    ) -> tuple[int, int | None]:
        cutoff = int(now_ms_value) - int(older_than_ms)
        async with self._session_factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(
                    Notification.status == "PENDING",
                    Notification.created_at < cutoff,
                    or_(
                        Notification.next_attempt_at.is_(None),
                        Notification.next_attempt_at <= now_ms_value,
                    ),
                )
            )
            oldest = await session.scalar(
                select(func.min(Notification.created_at)).where(
                    Notification.status == "PENDING",
                    Notification.created_at < cutoff,
                )
            )
            return int(count or 0), (int(oldest) if oldest is not None else None)

    async def get_bapi_last_ok_at(self) -> int | None:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(func.max(TokenInfoCache.fetched_at)).where(
                    TokenInfoCache.ok.is_(True)
                )
            )
            return int(value) if value is not None else None

    async def enqueue_system_notification(
        self,
        *,
        dedupe_key: str,
        chat_id: str,
        text: str,
        expires_at: int,
        created_at: int,
    ) -> bool:
        async with self._session_factory() as session:
            exists = await session.scalar(
                select(Notification.id).where(
                    Notification.dedupe_key == dedupe_key
                )
            )
            if exists is not None:
                return False
            session.add(
                Notification(
                    dedupe_key=dedupe_key,
                    kind="SYSTEM",
                    signal_id=None,
                    chat_id=chat_id,
                    text=text,
                    status="PENDING",
                    attempts=0,
                    next_attempt_at=None,
                    expires_at=expires_at,
                    created_at=created_at,
                )
            )
            try:
                await session.commit()
                return True
            except IntegrityError:
                await session.rollback()
                return False


class HousekeepingService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: HousekeepingRepository,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._clock = clock or now_ms

    async def run_once(self, *, now_ms_value: int | None = None) -> dict[str, Any]:
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        klines_cutoff, near_miss_cutoff = retention_cutoffs(now, settings)
        external_cutoff = int(now) - settings.external_context_retention_days * DAY_MS
        try:
            deleted_klines = await self._repo.delete_klines_before(klines_cutoff)
            deleted_near_misses = await self._repo.delete_near_misses_before(
                near_miss_cutoff
            )
            deleted_external = await self._repo.delete_external_before(external_cutoff)
        except Exception as exc:
            await self._repo.record_job(
                "housekeeping",
                ok=False,
                error=f"{type(exc).__name__}: {str(exc)[:150]}",
                now_ms_value=now,
            )
            raise
        meta = {
            "deleted_klines": deleted_klines,
            "deleted_near_misses": deleted_near_misses,
            "deleted_external": deleted_external,
            "klines_cutoff_ms": klines_cutoff,
            "near_miss_cutoff_ms": near_miss_cutoff,
            "external_cutoff_ms": external_cutoff,
        }
        await self._repo.record_job(
            "housekeeping", ok=True, meta=meta, now_ms_value=now
        )
        if deleted_klines or deleted_near_misses or deleted_external:
            logger.info(
                "Housekeeping cleaned old rows",
                extra={"job": "housekeeping", "context": meta},
            )
        return meta

    async def record_error(
        self, job: str, exc: Exception, *, now_ms_value: int | None = None
    ) -> None:
        now = now_ms_value if now_ms_value is not None else self._clock()
        try:
            await self._repo.record_job(
                job,
                ok=False,
                error=f"{type(exc).__name__}: {str(exc)[:150]}",
                now_ms_value=now,
            )
        except Exception:
            logger.exception("Record job error failed", extra={"job": "housekeeping"})


async def housekeeping_loop(
    service: HousekeepingService,
    settings_provider: Callable[[], Settings],
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            await service.run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Housekeeping loop error", extra={"job": "housekeeping"})
        timeout = max(300.0, settings_provider().housekeeping_interval_min * 60.0)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass


@dataclass(slots=True)
class HealthSnapshot:
    now_ms: int
    ws_age_s: float | None
    live_store_present: bool
    blocked_until_ms: int
    blocked_reason: str | None
    api_state_error: str | None
    stuck_pending_count: int
    oldest_stuck_created_at: int | None
    bapi_last_ok_at: int | None


@dataclass(slots=True)
class SystemAlert:
    key: str
    message: str


def evaluate_system_alerts(
    snapshot: HealthSnapshot, settings: Settings
) -> list[SystemAlert]:
    """Hàm thuần: quyết định cảnh báo hệ thống từ snapshot (không I/O)."""
    alerts: list[SystemAlert] = []
    if (
        snapshot.live_store_present
        and snapshot.ws_age_s is not None
        and snapshot.ws_age_s > settings.ws_alert_stale_sec
    ):
        age_txt = f"{snapshot.ws_age_s:.0f}s"
        alerts.append(
            SystemAlert(
                "WS_STALE",
                f"WS mark price stale quá {settings.ws_alert_stale_sec}s (age {age_txt}).",
            )
        )
    if snapshot.blocked_until_ms > snapshot.now_ms:
        remaining_s = (snapshot.blocked_until_ms - snapshot.now_ms) / 1000.0
        alerts.append(
            SystemAlert(
                "REST_BLOCKED",
                f"Binance REST đang bị chặn ({snapshot.blocked_reason or '429/418'}), còn {remaining_s:.0f}s.",
            )
        )
    if snapshot.api_state_error:
        alerts.append(
            SystemAlert(
                "API_STATE_ERROR",
                f"Không đọc được api_state: {snapshot.api_state_error} (fail-closed).",
            )
        )
    if snapshot.stuck_pending_count > 0:
        oldest_txt = (
            vn_time_str(snapshot.oldest_stuck_created_at)
            if snapshot.oldest_stuck_created_at is not None
            else "-"
        )
        alerts.append(
            SystemAlert(
                "NOTIFY_STUCK",
                f"Có {snapshot.stuck_pending_count} notification PENDING kẹt quá {settings.notify_stuck_alert_sec}s (cũ nhất {oldest_txt}).",
            )
        )
    if snapshot.bapi_last_ok_at is not None:
        age_ms = snapshot.now_ms - snapshot.bapi_last_ok_at
        if age_ms > settings.bapi_cache_alert_hours * HOUR_MS:
            age_h = age_ms / HOUR_MS
            alerts.append(
                SystemAlert(
                    "BAPI_CACHE_STALE",
                    f"Cache BAPI token info đã cũ {age_h:.1f}h (> {settings.bapi_cache_alert_hours}h).",
                )
            )
    return alerts


def format_system_alert_text(alert: SystemAlert, *, now_ms_value: int) -> str:
    safe_msg = html.escape(alert.message)
    return (
        f"⚠️ <b>CẢNH BÁO HỆ THỐNG — {html.escape(alert.key)}</b>\n"
        f"{safe_msg}\n"
        f"Lúc: {html.escape(vn_time_str(now_ms_value))} (giờ VN)"
    )


class SystemHealthMonitor:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: HousekeepingRepository,
        *,
        live_store: Any | None = None,
        api_state_store: Any | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._live_store = live_store
        self._api_state_store = api_state_store
        self._clock = clock or now_ms

    async def load_snapshot(self, now: int) -> HealthSnapshot:
        settings = self._settings_provider()
        ws_age_s = (
            self._live_store.age_s(now)
            if self._live_store is not None and hasattr(self._live_store, "age_s")
            else None
        )
        blocked_until = 0
        blocked_reason = None
        api_state_error = None
        if self._api_state_store is not None:
            try:
                state = await self._api_state_store.get()
                blocked_until = int(state.blocked_until_ms or 0)
                blocked_reason = state.blocked_reason
            except Exception as exc:
                api_state_error = type(exc).__name__
        stuck_count, oldest = await self._repo.count_stuck_notifications(
            now, settings.notify_stuck_alert_sec * 1000
        )
        bapi_last_ok = await self._repo.get_bapi_last_ok_at()
        return HealthSnapshot(
            now_ms=now,
            ws_age_s=ws_age_s,
            live_store_present=self._live_store is not None,
            blocked_until_ms=blocked_until,
            blocked_reason=blocked_reason,
            api_state_error=api_state_error,
            stuck_pending_count=stuck_count,
            oldest_stuck_created_at=oldest,
            bapi_last_ok_at=bapi_last_ok,
        )

    async def run_once(self, *, now_ms_value: int | None = None) -> list[str]:
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        snapshot = await self.load_snapshot(now)
        alerts = evaluate_system_alerts(snapshot, settings)
        if not alerts:
            return []
        chat_id = settings.telegram_chat_id.strip()
        can_tg = bool(settings.tg_notify_system and chat_id)
        bucket_ms = settings.health_alert_interval_min * 60_000
        bucket = now // bucket_ms
        for alert in alerts:
            logger.warning(
                "System alert",
                extra={
                    "job": "health_monitor",
                    "context": {"alert": alert.key, "message": alert.message},
                },
            )
            if can_tg:
                text = format_system_alert_text(alert, now_ms_value=now)
                await self._repo.enqueue_system_notification(
                    dedupe_key=f"SYSTEM:{alert.key}:{bucket}",
                    chat_id=chat_id,
                    text=text,
                    expires_at=max(now + 60_000, (bucket + 1) * bucket_ms),
                    created_at=now,
                )
        return [a.key for a in alerts]


async def health_monitor_loop(
    monitor: SystemHealthMonitor,
    settings_provider: Callable[[], Settings],
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            await monitor.run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Health monitor loop error", extra={"job": "health_monitor"})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
        except asyncio.TimeoutError:
            pass
