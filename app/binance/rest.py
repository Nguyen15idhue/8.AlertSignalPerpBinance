"""Gateway REST Binance USDⓈ-M duy nhất (v1.2).

Mọi request fapi (app, poller, backfill, retry, account, script ad-hoc) phải đi
qua đây để:
- áp RateLimiter dùng chung (700 prod + 100 reserve + 300 adhoc);
- kiểm tra api_state.blocked_until trước mỗi request/retry (fail-closed nếu
  không đọc được DB);
- xử lý 429/418: tôn trọng Retry-After, ghi blocked_until/ban_count/ramp_until
  vào DB dùng chung, không retry ngay;
- đọc header X-MBX-USED-WEIGHT-1M sau mỗi response.
"""
from __future__ import annotations

import asyncio
import email.utils
import logging
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.binance.ratelimit import (
    Priority,
    RateLimitLease,
    RateLimiter,
    estimate_weight,
    klines_weight,
    parse_priority,
)
from app.config import Settings
from app.models import ApiState

logger = logging.getLogger(__name__)

STATE_KEY = "rate_limit"
BAN_FALLBACK_WAIT_SEC = (120, 300, 900, 1800)  # 2 → 5 → 15 → 30 phút
BAN_COUNTER_RESET_MS = 24 * 60 * 60 * 1000


class ApiStateUnavailable(RuntimeError):
    """Không đọc/ghi được api_state → fail-closed, không gửi request."""


class BinanceBlockedError(RuntimeError):
    def __init__(self, blocked_until_ms: int, reason: str, now_ms: int) -> None:
        self.blocked_until_ms = int(blocked_until_ms)
        self.reason = reason
        self.remaining_ms = max(0, self.blocked_until_ms - int(now_ms))
        super().__init__(
            f"Binance REST blocked ({reason}) tới {self.blocked_until_ms} "
            f"(còn {self.remaining_ms / 1000:.1f}s)"
        )


class BinanceHttpError(RuntimeError):
    def __init__(self, status_code: int, message: str, body: str | None = None) -> None:
        self.status_code = int(status_code)
        self.body = (body or "")[:500]
        super().__init__(f"HTTP {status_code}: {message}")


class BinanceNetworkError(RuntimeError):
    pass


@dataclass(slots=True)
class ApiStateSnapshot:
    blocked_until_ms: int = 0
    blocked_reason: str | None = None
    last_status_at_ms: int | None = None
    last_retry_after_s: int | None = None
    last_418_at_ms: int | None = None
    ban_count: int = 0
    ramp_until_ms: int = 0
    last_worker: str | None = None

    @classmethod
    def from_json(cls, value: Any) -> "ApiStateSnapshot":
        if not isinstance(value, dict):
            return cls()
        return cls(
            blocked_until_ms=int(value.get("blocked_until_ms") or 0),
            blocked_reason=value.get("blocked_reason"),
            last_status_at_ms=(
                int(value["last_status_at_ms"])
                if value.get("last_status_at_ms") is not None
                else None
            ),
            last_retry_after_s=(
                int(value["last_retry_after_s"])
                if value.get("last_retry_after_s") is not None
                else None
            ),
            last_418_at_ms=(
                int(value["last_418_at_ms"])
                if value.get("last_418_at_ms") is not None
                else None
            ),
            ban_count=int(value.get("ban_count") or 0),
            ramp_until_ms=int(value.get("ramp_until_ms") or 0),
            last_worker=value.get("last_worker"),
        )

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    def is_blocked(self, now_ms: int) -> bool:
        return self.blocked_until_ms > now_ms

    def is_ramp(self, now_ms: int) -> bool:
        return self.ramp_until_ms > now_ms and self.blocked_until_ms <= now_ms


class ApiStateStore(Protocol):
    async def get(self) -> ApiStateSnapshot: ...

    async def save_block(self, candidate: ApiStateSnapshot) -> ApiStateSnapshot: ...


class MemoryApiStateStore:
    """Store trong RAM cho unit test/CLI không DB."""

    def __init__(self) -> None:
        self._state = ApiStateSnapshot()

    async def get(self) -> ApiStateSnapshot:
        return ApiStateSnapshot(**self._state.to_json())

    async def save_block(self, candidate: ApiStateSnapshot) -> ApiStateSnapshot:
        current = self._state
        if candidate.blocked_until_ms < current.blocked_until_ms:
            candidate = current
        else:
            if candidate.ramp_until_ms < current.ramp_until_ms:
                candidate.ramp_until_ms = current.ramp_until_ms
        self._state = ApiStateSnapshot(**candidate.to_json())
        return await self.get()


class DBApiStateStore:
    """api_state dùng chung mọi process (MySQL)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock or now_ms

    async def get(self) -> ApiStateSnapshot:
        try:
            async with self._session_factory() as session:
                row = await session.get(ApiState, STATE_KEY)
                if row is None:
                    return ApiStateSnapshot()
                return ApiStateSnapshot.from_json(row.v)
        except Exception as exc:
            raise ApiStateUnavailable(type(exc).__name__) from exc

    async def save_block(self, candidate: ApiStateSnapshot) -> ApiStateSnapshot:
        now = self._clock()
        try:
            async with self._session_factory() as session:
                row = (
                    await session.execute(
                        select(ApiState)
                        .where(ApiState.k == STATE_KEY)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                current = (
                    ApiStateSnapshot.from_json(row.v) if row else ApiStateSnapshot()
                )
                if candidate.blocked_until_ms >= current.blocked_until_ms:
                    merged = ApiStateSnapshot(**candidate.to_json())
                    if merged.ramp_until_ms < current.ramp_until_ms:
                        merged.ramp_until_ms = current.ramp_until_ms
                else:
                    merged = current
                payload = merged.to_json()
                if row is None:
                    session.add(ApiState(k=STATE_KEY, v=payload, updated_at=now))
                else:
                    row.v = payload
                    row.updated_at = now
                await session.commit()
                return merged
        except Exception as exc:
            raise ApiStateUnavailable(type(exc).__name__) from exc


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_retry_after(value: str | None, now_ms_value: int) -> int | None:
    """Parse Retry-After (giây hoặc HTTP-date) → giây; None nếu thiếu/sai."""
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
        if seconds != seconds or seconds in (float("inf"), float("-inf")):
            return None
        value = int(seconds)
        return value if value >= 1 else None
    except (ValueError, OverflowError):
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.fromtimestamp(now_ms_value / 1000, tz=timezone.utc))
        seconds = int(delta.total_seconds())
        return seconds if seconds >= 1 else None
    except Exception:
        return None


def compute_block_state(
    settings: Settings,
    now: int,
    state: ApiStateSnapshot,
    status: int,
    retry_after_s: int | None,
    *,
    worker: str = "app",
    jitter_s: float = 0.0,
) -> tuple[ApiStateSnapshot, int]:
    """Tính block state 429/418 dùng chung cho mọi client fapi (REST + account)."""
    max_wait_s = max(1, int(settings.ban_max_wait_min)) * 60
    if status == 429:
        wait_s = retry_after_s if retry_after_s is not None else 60
        wait_s = max(1, min(wait_s, max_wait_s))
        blocked_until = now + int(wait_s * 1000) + int(jitter_s * 1000)
        candidate = ApiStateSnapshot(
            blocked_until_ms=blocked_until,
            blocked_reason="429",
            last_status_at_ms=now,
            last_retry_after_s=retry_after_s,
            last_418_at_ms=state.last_418_at_ms,
            ban_count=state.ban_count,
            ramp_until_ms=blocked_until + int(settings.resume_ramp_min) * 60_000,
            last_worker=worker,
        )
        return candidate, wait_s
    # 418
    last_418 = state.last_418_at_ms
    if last_418 is not None and now - last_418 <= BAN_COUNTER_RESET_MS:
        new_count = max(1, state.ban_count) + 1
    else:
        new_count = 1
    if retry_after_s is not None:
        base_wait_s = max(1, min(retry_after_s, max_wait_s))
    else:
        seq_idx = min(new_count - 1, len(BAN_FALLBACK_WAIT_SEC) - 1)
        base_wait_s = BAN_FALLBACK_WAIT_SEC[seq_idx]
    multiplier = 2 ** max(0, new_count - 1)
    wait_eff_s = max(1, min(base_wait_s * multiplier, max_wait_s))
    blocked_until = (
        now
        + wait_eff_s * 1000
        + int(settings.ban_cooldown_extra_sec) * 1000
        + int(jitter_s * 1000)
    )
    candidate = ApiStateSnapshot(
        blocked_until_ms=blocked_until,
        blocked_reason="418",
        last_status_at_ms=now,
        last_retry_after_s=retry_after_s,
        last_418_at_ms=now,
        ban_count=new_count,
        ramp_until_ms=blocked_until + int(settings.resume_ramp_min) * 60_000,
        last_worker=worker,
    )
    return candidate, wait_eff_s


class BinanceRestClient:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        limiter: RateLimiter,
        state_store: ApiStateStore,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], int] | None = None,
        sleep: Callable[[float], Any] | None = None,
        rng: random.Random | None = None,
        retry_delays: tuple[float, float, float] = (0.5, 1.5, 4.0),
        worker: str = "app",
        base_url: str | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._limiter = limiter
        self._state_store = state_store
        self._clock = clock or now_ms
        self._sleep = sleep or asyncio.sleep
        self._rng = rng or random.Random()
        self._retry_delays = retry_delays
        self.worker = worker
        self._local_blocked_until_ms = 0
        self._local_blocked_reason: str | None = None
        self._base_url = base_url
        self._owns_client = client is None
        settings = settings_provider()
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(15.0, connect=8.0),
            "follow_redirects": False,
            "headers": {"User-Agent": "pump-short-radar/1.0"},
        }
        if transport is not None:
            kwargs["transport"] = transport
        self._client = client or httpx.AsyncClient(
            base_url=(base_url or settings.binance_fapi_base_url).rstrip("/"),
            **kwargs,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _base(self) -> str:
        return (self._base_url or self._settings_provider().binance_fapi_base_url).rstrip("/")

    async def _preflight(self) -> ApiStateSnapshot:
        now = self._clock()
        if self._local_blocked_until_ms > now:
            raise BinanceBlockedError(
                self._local_blocked_until_ms,
                self._local_blocked_reason or "418",
                now,
            )
        state = await self._state_store.get()
        if state.is_blocked(now):
            self._limiter.set_ramp_until(state.ramp_until_ms)
            raise BinanceBlockedError(state.blocked_until_ms, state.blocked_reason or "429", now)
        self._limiter.set_ramp_until(state.ramp_until_ms if state.is_ramp(now) else 0)
        return state

    def _jitter_seconds(self, max_jitter: float) -> float:
        if max_jitter <= 0:
            return 0.0
        return float(self._rng.uniform(0, max_jitter))

    def _compute_block_state(
        self,
        now: int,
        state: ApiStateSnapshot,
        status: int,
        retry_after_s: int | None,
    ) -> tuple[ApiStateSnapshot, int]:
        settings = self._settings_provider()
        jitter_s = self._jitter_seconds(float(settings.rate_limit_jitter_sec))
        return compute_block_state(
            settings,
            now,
            state,
            status,
            retry_after_s,
            worker=self.worker,
            jitter_s=jitter_s,
        )

    async def _record_block(
        self, state: ApiStateSnapshot, status: int, response: httpx.Response
    ) -> BinanceBlockedError:
        now = self._clock()
        retry_after_s = parse_retry_after(
            response.headers.get("retry-after"), now
        )
        candidate, wait_s = self._compute_block_state(
            now, state, status, retry_after_s
        )
        try:
            saved = await self._state_store.save_block(candidate)
        except ApiStateUnavailable as exc:
            logger.error(
                "Không ghi được api_state sau %s; fail-closed trong RAM",
                status,
                extra={"job": "rate_limit", "context": {"error": str(exc)}},
            )
            saved = candidate
        # Luôn lưu block trong RAM của process này dù DB ghi lỗi (fail-closed).
        if saved.blocked_until_ms >= self._local_blocked_until_ms:
            self._local_blocked_until_ms = saved.blocked_until_ms
            self._local_blocked_reason = saved.blocked_reason or str(status)
        self._limiter.set_ramp_until(saved.ramp_until_ms)
        logger.warning(
            "Binance REST rate limited",
            extra={
                "job": "rate_limit",
                "context": {
                    "status": status,
                    "retry_after_s": retry_after_s,
                    "wait_s": wait_s,
                    "blocked_until_ms": saved.blocked_until_ms,
                    "ban_count": saved.ban_count,
                    "worker": self.worker,
                },
            },
        )
        return BinanceBlockedError(saved.blocked_until_ms, str(status), now)

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        weight: int | None = None,
        priority: str | int | Priority = "COLD",
        bucket: str = "prod",
        timeout: float | None = None,
    ) -> Any:
        prio = parse_priority(priority)
        if bucket not in ("prod", "reserve", "adhoc"):
            raise ValueError(f"bucket không hợp lệ: {bucket}")
        weight_est = weight if weight is not None else estimate_weight(path, params)
        settings = self._settings_provider()
        attempts = 4  # 1 lần gốc + tối đa 3 lần retry (0.5/1.5/4s)
        last_error: Exception | None = None
        for attempt in range(attempts):
            state = await self._preflight()
            lease: RateLimitLease = await self._limiter.acquire(
                weight_est, priority=prio, bucket=bucket, timeout=timeout
            )
            try:
                # Re-check sau khi lấy lease để tránh gửi khi vừa bị block.
                state2 = await self._state_store.get()
                now = self._clock()
                if self._local_blocked_until_ms > now:
                    raise BinanceBlockedError(
                        self._local_blocked_until_ms,
                        self._local_blocked_reason or "418",
                        now,
                    )
                if state2.is_blocked(now):
                    raise BinanceBlockedError(
                        state2.blocked_until_ms, state2.blocked_reason or "429", now
                    )
                self._limiter.set_ramp_until(
                    state2.ramp_until_ms if state2.is_ramp(now) else 0
                )
                response = await self._client.request(
                    method,
                    path,
                    params=params,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    delay = self._retry_delays[attempt] + self._jitter_seconds(0.25)
                    await self._sleep(delay)
                    continue
                raise BinanceNetworkError(
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                ) from exc
            finally:
                lease.release()
            # Cập nhật weight server từ header nếu có.
            raw_used = response.headers.get("X-MBX-USED-WEIGHT-1M") or response.headers.get(
                "x-mbx-used-weight-1m"
            )
            if raw_used and raw_used.isdigit():
                self._limiter.update_server_weight(int(raw_used), self._clock())
            if response.status_code in (429, 418):
                raise await self._record_block(state2, response.status_code, response)
            if response.status_code >= 500:
                body = response.text[:300]
                last_error = BinanceHttpError(
                    response.status_code, "server error", body
                )
                if attempt < attempts - 1:
                    delay = self._retry_delays[attempt] + self._jitter_seconds(0.25)
                    await self._sleep(delay)
                    continue
                raise last_error
            if response.status_code >= 400:
                raise BinanceHttpError(
                    response.status_code, "client error", response.text[:300]
                )
            try:
                return response.json()
            except ValueError as exc:
                raise BinanceHttpError(
                    response.status_code, "invalid JSON", response.text[:200]
                ) from exc
        raise BinanceNetworkError(str(last_error))

    async def get_time(self) -> dict[str, Any]:
        data = await self.request_json("GET", "/fapi/v1/time", weight=1, priority="HOT", bucket="prod")
        return data if isinstance(data, dict) else {}

    async def get_exchange_info(self) -> dict[str, Any]:
        data = await self.request_json(
            "GET", "/fapi/v1/exchangeInfo", weight=1, priority="COLD", bucket="prod"
        )
        return data if isinstance(data, dict) else {}

    async def get_ticker_24h(self) -> list[dict[str, Any]]:
        data = await self.request_json(
            "GET",
            "/fapi/v1/ticker/24hr",
            weight=40,
            priority="HOT",
            bucket="prod",
        )
        return data if isinstance(data, list) else []

    async def get_klines(
        self,
        symbol: str,
        interval: str = "1m",
        limit: int = 3,
        *,
        priority: str = "COLD",
        bucket: str = "prod",
        timeout: float | None = None,
    ) -> list[list[Any]]:
        data = await self.request_json(
            "GET",
            "/fapi/v1/klines",
            params={"symbol": symbol, "interval": interval, "limit": limit},
            weight=klines_weight(limit),
            priority=priority,
            bucket=bucket,
            timeout=timeout,
        )
        return data if isinstance(data, list) else []

    async def get_funding_info(self) -> list[dict[str, Any]]:
        data = await self.request_json(
            "GET", "/fapi/v1/fundingInfo", weight=1, priority="COLD", bucket="prod"
        )
        return data if isinstance(data, list) else []

    async def get_open_interest(
        self, symbol: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        data = await self.request_json(
            "GET",
            "/fapi/v1/openInterest",
            params={"symbol": symbol},
            weight=1,
            priority="WARM",
            bucket="prod",
            timeout=timeout,
        )
        return data if isinstance(data, dict) else {}
