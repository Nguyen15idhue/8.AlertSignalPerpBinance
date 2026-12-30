"""REST API nền cho P0: health, metrics, connectivity, trang chủ placeholder."""
from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

logger = logging.getLogger(__name__)
router = APIRouter()


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _db_health(database: Any) -> tuple[bool, int | None, str | None]:
    try:
        ok = bool(await database.ping())
        if not ok:
            return False, None, "DatabasePingFailed"
        pending = await database.count_pending_notifications()
        return True, int(pending), None
    except Exception as exc:
        logger.warning(
            "Health check database error",
            extra={"job": "healthz", "context": {"error": type(exc).__name__}},
        )
        return False, None, type(exc).__name__


@router.get("/", include_in_schema=False)
async def index() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='vi'><meta charset='utf-8'>"
        "<title>Pump-Short Radar</title>"
        "<body><h1>Pump-Short Radar</h1><p>P0 skeleton — dashboard sẽ có ở P2.</p></body></html>"
    )


@router.get("/api/healthz")
async def healthz(request: Request) -> JSONResponse:
    database = request.app.state.database
    connectivity = request.app.state.connectivity
    db_ok, pending, db_error = await _db_health(database)

    ws_last_msg_at = getattr(request.app.state, "ws_last_msg_at", None)
    ws_age_s = (
        round((_now_ms() - ws_last_msg_at) / 1000, 1)
        if isinstance(ws_last_msg_at, (int, float))
        else None
    )
    connectivity_summary = connectivity.health_summary()
    rate_limit: dict[str, Any] | None = None
    blocked = False
    state_store = getattr(request.app.state, "api_state_store", None)
    if state_store is not None:
        try:
            state = await state_store.get()
            now = _now_ms()
            remaining_s = max(0.0, (state.blocked_until_ms - now) / 1000)
            blocked = remaining_s > 0
            ramp_remaining_s = max(0.0, (state.ramp_until_ms - now) / 1000)
            rate_limit = {
                "blocked_until_ms": state.blocked_until_ms,
                "remaining_s": round(remaining_s, 1),
                "reason": state.blocked_reason,
                "ramp_until_ms": state.ramp_until_ms,
                "ramp_remaining_s": round(ramp_remaining_s, 1),
                "ban_count": state.ban_count,
                "last_418_at_ms": state.last_418_at_ms,
            }
        except Exception as exc:
            rate_limit = {"error": type(exc).__name__}
            blocked = True
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        try:
            rate_limit = (rate_limit or {}) | {"limiter": limiter.snapshot()}
        except Exception:
            pass
    healthy = db_ok and not blocked
    payload: dict[str, Any] = {
        "status": "ok" if healthy else "degraded",
        "time_ms": _now_ms(),
        "db": {"ok": db_ok, "pending_notifications": pending},
        "ws_age_s": ws_age_s,
        "poller": getattr(request.app.state, "poller_status", "not_started"),
        "notify_pending": pending,
        "jobs": [],
        "connectivity": connectivity_summary,
        "rate_limit": rate_limit,
    }
    if db_error:
        payload["db"]["error"] = db_error
    return JSONResponse(payload, status_code=200 if healthy else 503)


@router.get("/api/connectivity")
async def connectivity_check(request: Request) -> dict[str, Any]:
    """Kiểm tra tươi Binance REST, Binance WS và Telegram (đã qua Basic Auth)."""
    result = await request.app.state.connectivity.check_all()
    return result


@router.get("/metrics")
async def metrics(request: Request) -> PlainTextResponse:
    database = request.app.state.database
    connectivity = request.app.state.connectivity
    db_ok, pending, _ = await _db_health(database)
    conn = connectivity.health_summary()

    def flag(value: Any) -> int:
        return 1 if value is True else 0

    lines = [
        "# HELP pumpshort_up Process is up",
        "# TYPE pumpshort_up gauge",
        "pumpshort_up 1",
        "# HELP pumpshort_db_up Database ping status",
        "# TYPE pumpshort_db_up gauge",
        f"pumpshort_db_up {flag(db_ok)}",
        "# HELP pumpshort_notify_pending Pending Telegram notifications",
        "# TYPE pumpshort_notify_pending gauge",
        f"pumpshort_notify_pending {pending if pending is not None else -1}",
        "# HELP pumpshort_connectivity_checked_age_seconds Age of cached connectivity result",
        "# TYPE pumpshort_connectivity_checked_age_seconds gauge",
        f"pumpshort_connectivity_checked_age_seconds {conn.get('age_s') if conn.get('age_s') is not None else -1}",
        "# HELP pumpshort_connectivity_binance_rest_ok Binance REST check status",
        "# TYPE pumpshort_connectivity_binance_rest_ok gauge",
        f"pumpshort_connectivity_binance_rest_ok {flag(conn.get('binance_rest_ok'))}",
        "# HELP pumpshort_connectivity_binance_ws_ok Binance WS check status",
        "# TYPE pumpshort_connectivity_binance_ws_ok gauge",
        f"pumpshort_connectivity_binance_ws_ok {flag(conn.get('binance_ws_ok'))}",
        "# HELP pumpshort_connectivity_telegram_ok Telegram check status (-1 = skipped)",
        "# TYPE pumpshort_connectivity_telegram_ok gauge",
        f"pumpshort_connectivity_telegram_ok {1 if conn.get('telegram_ok') is True else (0 if conn.get('telegram_ok') is False else -1)}",
    ]
    return PlainTextResponse("\n".join(lines) + "\n")
