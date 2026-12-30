"""Token bucket weight/phút cho Gateway Binance fapi (v1.2).

Phân bổ: production scheduled 700 + reserve 100 + ad-hoc 300 = 1100 weight/phút.
- Poll định kỳ chỉ dùng bucket "prod".
- Retry/reconcile/account burst dùng bucket "reserve".
- Backfill/scan dùng bucket "adhoc" và bị chặn khi production+reserve >70% tổng.
- Có ưu tiên ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc.
"""
from __future__ import annotations

import asyncio
import heapq
import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, Literal

from app.config import Settings

WindowKey = Literal["prod", "reserve", "adhoc"]
WINDOW_MS = 60_000


class Priority(IntEnum):
    ARMED_OPEN = 0
    HOT = 1
    WARM = 2
    COLD = 3
    BACKFILL = 4
    ADHOC = 5


_PRIORITY_BY_NAME: dict[str, Priority] = {
    "ARMED": Priority.ARMED_OPEN,
    "OPEN": Priority.ARMED_OPEN,
    "ARMED_OPEN": Priority.ARMED_OPEN,
    "ARMED/OPEN": Priority.ARMED_OPEN,
    "HOT": Priority.HOT,
    "WARM": Priority.WARM,
    "COLD": Priority.COLD,
    "BACKFILL": Priority.BACKFILL,
    "ADHOC": Priority.ADHOC,
}


def parse_priority(value: str | int | Priority) -> Priority:
    if isinstance(value, Priority):
        return value
    if isinstance(value, int):
        return Priority(max(0, min(value, int(Priority.ADHOC))))
    key = value.strip().upper()
    if key not in _PRIORITY_BY_NAME:
        raise ValueError(f"Priority không hợp lệ: {value}")
    return _PRIORITY_BY_NAME[key]


def klines_weight(limit: int) -> int:
    """Weight Binance cho GET /fapi/v1/klines theo limit (theo kế hoạch §4.8)."""
    if limit < 1:
        raise ValueError("limit phải >= 1")
    if limit < 100:
        return 1
    if limit < 500:
        return 2
    if limit < 1000:
        return 5
    if limit <= 1500:
        return 10
    raise ValueError("limit klines tối đa 1500 trong quy tắc gateway")


def estimate_weight(path: str, params: dict[str, Any] | None = None) -> int:
    """Ước lượng weight bảo thủ cho các endpoint fapi đang dùng."""
    params = params or {}
    normalized = path.split("?", 1)[0].rstrip("/")
    if normalized.endswith("/fapi/v1/klines"):
        return klines_weight(int(params.get("limit", 500)))
    if normalized.endswith("/fapi/v1/ticker/24hr"):
        return 1 if params.get("symbol") else 40
    return 1


class RateLimitTimeout(TimeoutError):
    """Không thể lấy ngân sách trong thời gian chờ."""


@dataclass(slots=True)
class _Event:
    ts_ms: float
    weight: int
    bucket: WindowKey


@dataclass(slots=True)
class _Waiter:
    priority: int
    seq: int
    weight: int
    bucket: WindowKey
    lease: RateLimitLease | None = None

    @property
    def granted(self) -> bool:
        return self.lease is not None


class RateLimitLease:
    """Lease giữ chỗ concurrency + weight cho một request; luôn release."""

    def __init__(self, limiter: "RateLimiter", weight: int, bucket: WindowKey) -> None:
        self._limiter = limiter
        self.weight = weight
        self.bucket = bucket
        self._released = False

    async def __aenter__(self) -> "RateLimitLease":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._limiter._release(self.weight, self.bucket)


class RateLimiter:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._clock = clock or (lambda: time.time() * 1000.0)
        self._events: deque[_Event] = deque()
        self._seq = 0
        self._heap: list[tuple[int, int, _Waiter]] = []
        self._in_flight = 0
        self._server_used = 0
        self._server_used_at_ms: float | None = None
        self._ramp_until_ms = 0
        self._cond: asyncio.Condition | None = None

    def _condition(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    def _now_ms(self) -> float:
        return float(self._clock())

    def set_ramp_until(self, ramp_until_ms: int | None) -> None:
        self._ramp_until_ms = int(ramp_until_ms or 0)

    def update_server_weight(self, used_weight: int, now_ms: float | None = None) -> None:
        """Cập nhật X-MBX-USED-WEIGHT-1M; limiter dùng max(local, server)."""
        if used_weight < 0:
            return
        self._server_used = int(used_weight)
        self._server_used_at_ms = (
            float(now_ms) if now_ms is not None else self._now_ms()
        )

    def _purge(self, now_ms: float) -> None:
        cutoff = now_ms - WINDOW_MS
        while self._events and self._events[0].ts_ms <= cutoff:
            self._events.popleft()
        if (
            self._server_used_at_ms is not None
            and now_ms - self._server_used_at_ms >= WINDOW_MS
        ):
            self._server_used = 0
            self._server_used_at_ms = None

    def _budgets(self, now_ms: float) -> dict[str, int]:
        settings = self._settings_provider()
        ramp = now_ms < self._ramp_until_ms
        factor = (
            float(settings.resume_after_ban_factor)
            if ramp
            else 1.0
        )
        total = max(1, math.floor(settings.rest_weight_budget_per_min * factor))
        prod = math.floor(settings.prod_weight_budget_per_min * factor)
        reserve = max(
            1, math.floor(settings.rest_reserve_weight_per_min * factor)
        )
        adhoc = math.floor(settings.adhoc_weight_budget_per_min * factor)
        return {"prod": prod, "reserve": reserve, "adhoc": adhoc, "total": total}

    def _usage(self, now_ms: float) -> tuple[dict[str, int], int]:
        self._purge(now_ms)
        by_bucket: dict[str, int] = {"prod": 0, "reserve": 0, "adhoc": 0}
        for event in self._events:
            by_bucket[event.bucket] += event.weight
        local_total = sum(by_bucket.values()) + sum(
            self._heap[i][2].weight for i in range(len(self._heap))
            if self._heap[i][2].granted
        )
        total = max(local_total, self._server_used)
        return by_bucket, total

    def _can_grant(self, weight: int, bucket: WindowKey, now_ms: float) -> bool:
        settings = self._settings_provider()
        budgets = self._budgets(now_ms)
        by_bucket, total = self._usage(now_ms)
        max_conc = (
            1
            if now_ms < self._ramp_until_ms
            else max(1, settings.rest_max_concurrency)
        )
        if self._in_flight >= max_conc:
            return False
        if total + weight > budgets["total"]:
            return False
        if by_bucket[bucket] + weight > budgets[bucket]:
            return False
        if bucket == "adhoc":
            # Dừng ad-hoc khi production + reserve thực tế > 70% tổng.
            prod_reserve_used = by_bucket["prod"] + by_bucket["reserve"]
            if prod_reserve_used > 0.7 * budgets["total"]:
                return False
            available = max(
                0,
                min(
                    budgets["adhoc"],
                    budgets["total"] - budgets["reserve"]
                    - max(by_bucket["prod"], 0),
                ),
            )
            if weight > available:
                return False
        return True

    def _grant(self, weight: int, bucket: WindowKey, now_ms: float) -> RateLimitLease:
        self._events.append(_Event(now_ms, weight, bucket))
        self._in_flight += 1
        return RateLimitLease(self, weight, bucket)

    def _release(self, weight: int, bucket: WindowKey) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        cond = self._cond
        if cond is not None:
            try:
                asyncio.get_running_loop().create_task(self._notify())
            except RuntimeError:
                pass

    async def _notify(self) -> None:
        cond = self._cond
        if cond is not None:
            async with cond:
                cond.notify_all()

    def try_acquire(
        self,
        weight: int,
        *,
        priority: str | int | Priority = "COLD",
        bucket: WindowKey = "prod",
    ) -> RateLimitLease | None:
        parse_priority(priority)
        if weight <= 0:
            weight = 1
        now_ms = self._now_ms()
        if not self._can_grant(weight, bucket, now_ms):
            return None
        return self._grant(weight, bucket, now_ms)

    async def acquire(
        self,
        weight: int,
        *,
        priority: str | int | Priority = "COLD",
        bucket: WindowKey = "prod",
        timeout: float | None = None,
    ) -> RateLimitLease:
        prio = parse_priority(priority)
        if weight <= 0:
            weight = 1
        cond = self._condition()
        waiter = _Waiter(
            priority=int(prio),
            seq=self._next_seq(),
            weight=weight,
            bucket=bucket,
        )
        deadline = (
            time.monotonic() + timeout if timeout is not None else None
        )
        try:
            async with cond:
                heapq.heappush(self._heap, (waiter.priority, waiter.seq, waiter))
                cond.notify_all()
            while True:
                async with cond:
                    self._dispatch_locked()
                    if waiter.granted and waiter.lease is not None:
                        return waiter.lease
                    if deadline is not None and time.monotonic() >= deadline:
                        self._remove_waiter(waiter)
                        raise RateLimitTimeout("Hết thời gian chờ ngân sách rate limit")
                    wait_timeout = 0.05
                    if deadline is not None:
                        wait_timeout = min(
                            wait_timeout,
                            max(0.0, deadline - time.monotonic()),
                        )
                    try:
                        await asyncio.wait_for(cond.wait(), timeout=wait_timeout)
                    except asyncio.TimeoutError:
                        pass
        except BaseException:
            self._remove_waiter(waiter)
            raise

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _remove_waiter(self, waiter: _Waiter) -> None:
        self._heap = [
            item for item in self._heap if item[2] is not waiter
        ]
        heapq.heapify(self._heap)

    def _dispatch_locked(self) -> None:
        """Cấp phát theo priority; nếu waiter cao nhất chưa đủ thì không cấp thấp hơn."""
        if not self._heap:
            return
        now_ms = self._now_ms()
        ordered = sorted(self._heap, key=lambda item: (item[0], item[1]))
        granted_any = False
        for _prio, _seq, waiter in ordered:
            if waiter.granted:
                self._remove_waiter(waiter)
                continue
            if not self._can_grant(waiter.weight, waiter.bucket, now_ms):
                break
            waiter.lease = self._grant(waiter.weight, waiter.bucket, now_ms)
            self._remove_waiter(waiter)
            granted_any = True
        if granted_any and self._cond is not None:
            self._cond.notify_all()

    def snapshot(self) -> dict[str, Any]:
        now_ms = self._now_ms()
        budgets = self._budgets(now_ms)
        by_bucket, total = self._usage(now_ms)
        return {
            "now_ms": int(now_ms),
            "used": {
                "prod": by_bucket["prod"],
                "reserve": by_bucket["reserve"],
                "adhoc": by_bucket["adhoc"],
                "total": total,
            },
            "budgets": budgets,
            "in_flight": self._in_flight,
            "ramp_active": now_ms < self._ramp_until_ms,
            "ramp_until_ms": self._ramp_until_ms,
            "server_weight_used": self._server_used,
        }

    def reset(self) -> None:
        self._events.clear()
        self._heap.clear()
        self._in_flight = 0
        self._server_used = 0
        self._server_used_at_ms = None
        self._ramp_until_ms = 0
