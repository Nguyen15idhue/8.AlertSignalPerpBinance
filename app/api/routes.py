"""REST API nền cho P0: health, metrics, connectivity, trang chủ placeholder."""
from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from sqlalchemy import func, select

from app.api.ui_ws import websocket_live_endpoint
from app.models import (
    AiChatMessage,
    AiChatToolCall,
    ExternalSnapshot,
    JobRun,
    Notification,
    PaperTrade,
    Signal,
    SignalAnalysis,
    Symbol,
)
from app.services.live import build_live_payload, symbol_to_dict
from app.services.queries import (
    get_klines,
    get_signal_detail,
    list_paper_trades,
    list_signals,
)
from app.services.settings_store import (
    InvalidSettingsError,
    SqlSettingsRepository,
    get_settings_payload,
    update_settings,
)
from app.services.stats import (
    BREAKDOWN_DIMS,
    get_breakdown,
    get_paper_summary,
)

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
async def index(request: Request):
    return _render_page(request, "dashboard.html")


def _ws_auth_token(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    manager = getattr(request.app.state, "settings_manager", None)
    if header.lower().startswith("basic ") and manager is not None:
        from app.api.ui_ws import make_ws_token

        current = manager.current
        return make_ws_token(current.web_username, current.web_password)
    return ""


def _render_page(request: Request, name: str, extra: dict[str, Any] | None = None):
    templates = request.app.state.templates
    manager = getattr(request.app.state, "settings_manager", None)
    account_enabled = False
    chat_enabled = False
    if manager is not None:
        cur = manager.current
        account_enabled = bool(
            cur.enable_private_account
            and cur.binance_api_key.strip()
            and cur.binance_api_secret.strip()
        )
        chat_enabled = bool(cur.enable_ai_chat)
    context: dict[str, Any] = {
        "request": request,
        "ws_auth": _ws_auth_token(request),
        "page": name.replace(".html", ""),
        "account_enabled": account_enabled,
        "chat_enabled": chat_enabled,
    }
    if extra:
        context.update(extra)
    return templates.TemplateResponse(request=request, name=name, context=context)


@router.get("/signals", include_in_schema=False)
async def signals_page(request: Request):
    return _render_page(request, "signals.html")


@router.get("/paper", include_in_schema=False)
async def paper_page(request: Request):
    return _render_page(request, "paper.html")


@router.get("/stats", include_in_schema=False)
async def stats_page(request: Request):
    return _render_page(request, "stats.html")


@router.get("/settings", include_in_schema=False)
async def settings_page(request: Request):
    return _render_page(request, "settings.html")


@router.get("/account", include_in_schema=False)
async def account_page(request: Request):
    manager = request.app.state.settings_manager
    current = manager.current
    enabled = bool(
        current.enable_private_account
        and current.binance_api_key.strip()
        and current.binance_api_secret.strip()
    )
    if not enabled:
        raise HTTPException(status_code=404, detail="My Account đang tắt")
    return _render_page(request, "account.html")


def _account_enabled(request: Request) -> bool:
    manager = request.app.state.settings_manager
    current = manager.current
    return bool(
        current.enable_private_account
        and current.binance_api_key.strip()
        and current.binance_api_secret.strip()
    )


@router.get("/api/account/summary")
async def api_account_summary(request: Request) -> JSONResponse:
    if not _account_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "My Account đang tắt"})
    service = getattr(request.app.state, "account_service", None)
    if service is None:
        return JSONResponse(
            status_code=503,
            content={"detail": "account_sync chưa chạy (background chưa bật?)"},
        )
    from app.services.account import AccountApiError, AccountDisabledError

    try:
        summary = await service.get_summary()
    except AccountDisabledError:
        return JSONResponse(status_code=404, content={"detail": "My Account đang tắt"})
    except AccountApiError as exc:
        return JSONResponse(
            status_code=503,
            content={"detail": f"Không đồng bộ được tài khoản: {exc}"},
        )
    except Exception:
        logger.exception("Account summary error", extra={"job": "account"})
        return JSONResponse(
            status_code=503,
            content={"detail": "Không đồng bộ được tài khoản"},
        )
    return JSONResponse(status_code=200, content=summary)


@router.get("/api/account/trades")
async def api_account_trades(
    request: Request,
    symbol: str | None = Query(None, max_length=24),
    from_time: int | None = Query(None, alias="from"),
    to_time: int | None = Query(None, alias="to"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    if not _account_enabled(request):
        raise HTTPException(status_code=404, detail="My Account đang tắt")
    database = request.app.state.database
    session_factory = getattr(database, "session_factory", None)
    if session_factory is None:
        return {"items": [], "page": page, "page_size": page_size, "total": 0}
    from app.services.account import SqlAccountRepository

    result = await SqlAccountRepository(session_factory).list_trades(
        symbol=symbol,
        from_ms=from_time,
        to_ms=to_time,
        page=page,
        page_size=page_size,
    )
    return {
        "items": result.items,
        "page": result.page,
        "page_size": result.page_size,
        "total": result.total,
    }


@router.get("/ws/live")
async def ws_live_http_hint() -> JSONResponse:
    return JSONResponse(
        status_code=426,
        content={"detail": "Dùng WebSocket /ws/live (Basic auth header hoặc query ?auth=base64)"},
    )


@router.websocket("/ws/live")
async def ws_live(websocket: WebSocket) -> None:
    await websocket_live_endpoint(websocket)


async def _load_job_runs(database: Any) -> list[dict[str, Any]]:
    session_factory = getattr(database, "session_factory", None)
    if session_factory is None:
        return []
    try:
        async with session_factory() as session:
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
    except Exception as exc:
        logger.warning(
            "Health check job_runs error",
            extra={"job": "healthz", "context": {"error": type(exc).__name__}},
        )
        return []


@router.get("/api/healthz")
async def healthz(request: Request) -> JSONResponse:
    database = request.app.state.database
    connectivity = request.app.state.connectivity
    db_ok, pending, db_error = await _db_health(database)

    ws_last_msg_at = getattr(request.app.state, "ws_last_msg_at", None)
    live_store = getattr(request.app.state, "live_store", None)
    if live_store is not None and getattr(live_store, "last_msg_at_ms", None) is not None:
        ws_last_msg_at = live_store.last_msg_at_ms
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
        except Exception as exc:
            logger.warning(
                "limiter snapshot error",
                extra={"job": "healthz", "context": {"error": type(exc).__name__}},
            )
    settings_manager = getattr(request.app.state, "settings_manager", None)
    current_settings = settings_manager.current if settings_manager is not None else None
    ws_stale_sec = current_settings.ws_stale_sec if current_settings is not None else 60
    if live_store is None:
        ws_ok = True
    else:
        ws_ok = ws_age_s is not None and ws_age_s <= ws_stale_sec
    poller_obj = getattr(request.app.state, "poller", None)
    poller_age_s: float | None = None
    poller_ok = True
    if poller_obj is not None and hasattr(poller_obj, "last_loop_at_ms"):
        poller_age_s = round(
            max(0.0, (_now_ms() - poller_obj.last_loop_at_ms) / 1000.0), 1
        )
        poller_ok = poller_age_s <= 180.0
    conn_status = connectivity_summary.get("status")
    connectivity_ok = conn_status != "degraded"
    jobs = await _load_job_runs(database)
    task_jobs = []
    tasks = getattr(request.app.state, "tasks", None) or []
    for task in tasks:
        name = task.get_name() if hasattr(task, "get_name") else "task"
        if task.cancelled():
            state_str = "cancelled"
        elif task.done():
            state_str = "failed"
        else:
            state_str = "running"
        task_jobs.append({"job": name, "state": state_str})
    jobs = jobs + task_jobs
    tasks_ok = all(j.get("state") != "failed" for j in task_jobs)
    healthy = db_ok and not blocked and ws_ok and poller_ok and connectivity_ok and tasks_ok
    payload: dict[str, Any] = {
        "status": "ok" if healthy else "degraded",
        "time_ms": _now_ms(),
        "db": {"ok": db_ok, "pending_notifications": pending},
        "ws_age_s": ws_age_s,
        "ws_ok": ws_ok,
        "poller": getattr(request.app.state, "poller_status", "not_started"),
        "poller_age_s": poller_age_s,
        "notify_pending": pending,
        "jobs": jobs,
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


@router.get("/api/symbols")
async def api_symbols(
    request: Request,
    in_universe: bool | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    database = request.app.state.database
    session_factory = getattr(database, "session_factory", None)
    if session_factory is None:
        return {"items": [], "page": page, "page_size": page_size, "total": 0}
    async with session_factory() as session:
        stmt = select(Symbol)
        count_stmt = select(func.count()).select_from(Symbol)
        if in_universe is not None:
            stmt = stmt.where(Symbol.in_universe.is_(in_universe))
            count_stmt = count_stmt.where(Symbol.in_universe.is_(in_universe))
        total = int((await session.scalar(count_stmt)) or 0)
        rows = (
            await session.execute(
                stmt.order_by(Symbol.symbol)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars().all()
    return {
        "items": [symbol_to_dict(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


@router.get("/api/ws-token")
async def api_ws_token(request: Request) -> dict[str, Any]:
    """Cấp WS token HMAC ngắn hạn mới (cần Basic auth) để client reconnect."""
    from app.api.ui_ws import WS_TOKEN_TTL_MS, make_ws_token

    manager = request.app.state.settings_manager
    current = manager.current
    return {
        "token": make_ws_token(current.web_username, current.web_password),
        "ttl_ms": WS_TOKEN_TTL_MS,
    }


@router.get("/api/live")
async def api_live(request: Request) -> dict[str, Any]:
    database = request.app.state.database
    live_store = getattr(request.app.state, "live_store", None)
    poller = getattr(request.app.state, "poller", None)
    manager = getattr(request.app.state, "settings_manager", None)
    if manager is None:
        return {
            "items": [],
            "count": 0,
            "ws_age_s": None,
            "ws_connected": False,
        }
    return await build_live_payload(database, live_store, poller, manager.current)


@router.get("/api/signals")
async def api_signals(
    request: Request,
    from_time: int | None = Query(None, alias="from"),
    to_time: int | None = Query(None, alias="to"),
    label: str | None = None,
    symbol: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    database = request.app.state.database
    return await list_signals(
        getattr(database, "session_factory", None),
        from_ms=from_time,
        to_ms=to_time,
        label=label,
        symbol=symbol,
        page=page,
        page_size=page_size,
    )


@router.get("/api/signals/{signal_id}")
async def api_signal_detail(request: Request, signal_id: int) -> dict[str, Any]:
    database = request.app.state.database
    data = await get_signal_detail(
        getattr(database, "session_factory", None), signal_id
    )
    if data is None:
        raise HTTPException(status_code=404, detail="signal not found")
    return data


@router.get("/api/paper")
async def api_paper(
    request: Request,
    strategy: str | None = Query(None, pattern="^(A_IMMEDIATE|B_CONFIRM)$"),
    status: str | None = Query(
        None, pattern="^(ARMED|OPEN|CLOSED|EXPIRED|CANCELLED)$"
    ),
    symbol: str | None = Query(None, max_length=24),
    from_time: int | None = Query(None, alias="from"),
    to_time: int | None = Query(None, alias="to"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    database = request.app.state.database
    return await list_paper_trades(
        getattr(database, "session_factory", None),
        strategy=strategy,
        status=status,
        symbol=symbol,
        from_ms=from_time,
        to_ms=to_time,
        page=page,
        page_size=page_size,
    )


@router.get("/api/paper/summary")
async def api_paper_summary(
    request: Request,
    strategy: str | None = Query(None, pattern="^(A_IMMEDIATE|B_CONFIRM)$"),
    symbol: str | None = Query(None, max_length=24),
    from_time: int | None = Query(None, alias="from"),
    to_time: int | None = Query(None, alias="to"),
) -> dict[str, Any]:
    database = request.app.state.database
    manager = request.app.state.settings_manager
    summary = await get_paper_summary(
        getattr(database, "session_factory", None),
        manager.current,
        from_ms=from_time,
        to_ms=to_time,
        strategy=strategy,
        symbol=symbol,
    )
    return {"generated_at": _now_ms(), **summary}


@router.get("/api/stats/breakdown")
async def api_stats_breakdown(
    request: Request,
    dim: str = Query("hour"),
    symbol: str | None = Query(None, max_length=24),
    from_time: int | None = Query(None, alias="from"),
    to_time: int | None = Query(None, alias="to"),
) -> dict[str, Any]:
    dims = [d.strip().lower() for d in dim.split(",") if d.strip()]
    invalid = [d for d in dims if d not in BREAKDOWN_DIMS]
    if invalid or not dims:
        raise HTTPException(
            status_code=422,
            detail=f"dim không hợp lệ: {invalid}; hợp lệ: {', '.join(BREAKDOWN_DIMS)}",
        )
    database = request.app.state.database
    result = await get_breakdown(
        getattr(database, "session_factory", None),
        dims=dims,
        from_ms=from_time,
        to_ms=to_time,
        symbol=symbol,
    )
    return {"generated_at": _now_ms(), **result}


@router.get("/api/stats/near-misses")
async def api_stats_near_misses(
    request: Request,
    from_time: int | None = Query(None, alias="from"),
    to_time: int | None = Query(None, alias="to"),
) -> dict[str, Any]:
    from app.services.stats import load_stats_data, near_miss_stats

    database = request.app.state.database
    data = await load_stats_data(
        getattr(database, "session_factory", None),
        from_ms=from_time,
        to_ms=to_time,
    )
    return {
        "generated_at": _now_ms(),
        **near_miss_stats(data.near_miss_failed),
    }


@router.post("/api/outcomes/recompute-labels")
async def api_recompute_labels(request: Request) -> JSONResponse:
    database = request.app.state.database
    session_factory = getattr(database, "session_factory", None)
    if session_factory is None:
        return JSONResponse(
            status_code=503, content={"detail": "database unavailable"}
        )
    from app.services.outcomes import OutcomeService, SqlOutcomeRepository

    manager = request.app.state.settings_manager
    service = OutcomeService(
        lambda: manager.current, SqlOutcomeRepository(session_factory)
    )
    changed = await service.recompute_labels()
    return JSONResponse(
        status_code=200,
        content={"changed": changed, "recomputed_at": _now_ms()},
    )


@router.get("/api/settings")
async def api_settings_get(request: Request) -> dict[str, Any]:
    manager = request.app.state.settings_manager
    database = request.app.state.database
    session_factory = getattr(database, "session_factory", None)
    repository = SqlSettingsRepository(session_factory) if session_factory else None
    return await get_settings_payload(manager, repository)


@router.put("/api/settings")
async def api_settings_put(request: Request) -> JSONResponse:
    manager = request.app.state.settings_manager
    database = request.app.state.database
    session_factory = getattr(database, "session_factory", None)
    if session_factory is None:
        return JSONResponse(
            status_code=503, content={"detail": "database unavailable"}
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400, content={"detail": "Body JSON không hợp lệ"}
        )
    if not isinstance(body, dict):
        return JSONResponse(
            status_code=400, content={"detail": "Body phải là JSON object"}
        )
    repository = SqlSettingsRepository(session_factory)
    try:
        result = await update_settings(
            manager, repository, body, now_ms_value=_now_ms()
        )
    except InvalidSettingsError as exc:
        return JSONResponse(
            status_code=400,
            content={"detail": exc.message, "errors": exc.errors},
        )
    return JSONResponse(status_code=200, content=result)


@router.get("/api/signals/{signal_id}/context")
async def api_signal_context(request: Request, signal_id: int) -> dict[str, Any]:
    database = request.app.state.database
    detail = await get_signal_detail(
        getattr(database, "session_factory", None), signal_id
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="signal not found")
    service = getattr(request.app.state, "signal_context_service", None)
    if service is None:
        return {
            "signal_id": signal_id,
            "status": "disabled",
            "providers": [],
            "risk_metrics": None,
            "deterministic_risk": None,
            "analysis": None,
            "missing_data": ["signal_context_not_started"],
            "note": "P6 signal_context chưa được khởi động (background task tắt).",
        }
    return await service.build_context_view(signal_id)


@router.post("/api/signals/{signal_id}/context/refresh")
async def api_signal_context_refresh(
    request: Request, signal_id: int
) -> JSONResponse:
    database = request.app.state.database
    detail = await get_signal_detail(
        getattr(database, "session_factory", None), signal_id
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="signal not found")
    service = getattr(request.app.state, "signal_context_service", None)
    if service is None:
        return JSONResponse(
            status_code=503,
            content={"detail": "P6 signal_context chưa được khởi động"},
        )
    result = await service.refresh_signal(signal_id)
    if result.get("rate_limited"):
        return JSONResponse(
            status_code=429,
            content={
                "detail": "Chỉ được làm mới context 1 lần/5 phút cho mỗi signal",
                "signal_id": signal_id,
            },
        )
    if result.get("not_found"):
        raise HTTPException(status_code=404, detail="signal not found")
    return JSONResponse(status_code=200, content=result)


@router.get("/chat", include_in_schema=False)
async def chat_page(request: Request):
    if not request.app.state.settings_manager.current.enable_ai_chat:
        raise HTTPException(status_code=404, detail="AI Chat đang tắt")
    return _render_page(request, "chat.html")


def _chat_enabled(request: Request) -> bool:
    return bool(request.app.state.settings_manager.current.enable_ai_chat)


def _chat_service(request: Request) -> Any | None:
    return getattr(request.app.state, "ai_chat_service", None)


@router.get("/api/chat/sessions")
async def api_chat_sessions(request: Request) -> JSONResponse:
    if not _chat_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "AI Chat đang tắt"})
    service = _chat_service(request)
    if service is None:
        return JSONResponse(status_code=503, content={"detail": "AI Chat chưa khởi động"})
    return JSONResponse(status_code=200, content={"items": await service.list_sessions()})


@router.post("/api/chat/sessions")
async def api_chat_create_session(request: Request) -> JSONResponse:
    if not _chat_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "AI Chat đang tắt"})
    service = _chat_service(request)
    if service is None:
        return JSONResponse(status_code=503, content={"detail": "AI Chat chưa khởi động"})
    try:
        body = await request.json() if (await request.body()) else {}
    except Exception:
        body = {}
    title = body.get("title") if isinstance(body, dict) else None
    session = await service.create_session(title=title)
    return JSONResponse(status_code=201, content=session)


@router.patch("/api/chat/sessions/{session_id}")
async def api_chat_rename_session(request: Request, session_id: int) -> JSONResponse:
    if not _chat_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "AI Chat đang tắt"})
    service = _chat_service(request)
    if service is None:
        return JSONResponse(status_code=503, content={"detail": "AI Chat chưa khởi động"})
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"detail": "Body JSON không hợp lệ"})
    title = body.get("title") if isinstance(body, dict) else None
    if not isinstance(title, str) or not title.strip():
        return JSONResponse(status_code=400, content={"detail": "Thiếu title"})
    updated = await service.rename_session(session_id, title)
    if updated is None:
        return JSONResponse(status_code=404, content={"detail": "session not found"})
    return JSONResponse(status_code=200, content=updated)


@router.delete("/api/chat/sessions/{session_id}")
async def api_chat_delete_session(request: Request, session_id: int) -> JSONResponse:
    if not _chat_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "AI Chat đang tắt"})
    service = _chat_service(request)
    if service is None:
        return JSONResponse(status_code=503, content={"detail": "AI Chat chưa khởi động"})
    deleted = await service.delete_session(session_id)
    if not deleted:
        return JSONResponse(status_code=404, content={"detail": "session not found"})
    return JSONResponse(status_code=200, content={"deleted": True, "id": session_id})


@router.get("/api/chat/sessions/{session_id}/messages")
async def api_chat_messages(request: Request, session_id: int) -> JSONResponse:
    if not _chat_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "AI Chat đang tắt"})
    service = _chat_service(request)
    if service is None:
        return JSONResponse(status_code=503, content={"detail": "AI Chat chưa khởi động"})
    messages = await service.get_messages(session_id)
    if messages is None:
        return JSONResponse(status_code=404, content={"detail": "session not found"})
    return JSONResponse(status_code=200, content={"items": messages})


@router.post("/api/chat/sessions/{session_id}/messages")
async def api_chat_send_message(request: Request, session_id: int):
    import json as _json

    if not _chat_enabled(request):
        return JSONResponse(status_code=404, content={"detail": "AI Chat đang tắt"})
    service = _chat_service(request)
    if service is None:
        return JSONResponse(status_code=503, content={"detail": "AI Chat chưa khởi động"})
    session = await service.get_session(session_id)
    if session is None:
        return JSONResponse(status_code=404, content={"detail": "session not found"})
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"detail": "Body JSON không hợp lệ"})
    content = body.get("content") if isinstance(body, dict) else None
    if not isinstance(content, str) or not content.strip():
        return JSONResponse(status_code=400, content={"detail": "Thiếu nội dung câu hỏi"})

    async def _event_stream():
        async for event in service.stream_message(session_id, content):
            yield f"data: {_json.dumps(event, ensure_ascii=False, default=str)}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/klines")
async def api_klines(
    request: Request,
    symbol: str = Query(..., min_length=3, max_length=24),
    interval: str = Query("1m", pattern="^(1m|5m|15m)$"),
    limit: int = Query(200, ge=1, le=1000),
    before: int | None = None,
) -> dict[str, Any]:
    database = request.app.state.database
    items = await get_klines(
        getattr(database, "session_factory", None),
        symbol=symbol,
        interval=interval,
        limit=limit,
        before_ms=before,
    )
    return {"symbol": symbol.upper(), "interval": interval, "items": items}


@router.post("/api/telegram/test")
async def api_telegram_test(request: Request) -> JSONResponse:
    database = request.app.state.database
    session_factory = getattr(database, "session_factory", None)
    manager = getattr(request.app.state, "settings_manager", None)
    if session_factory is None or manager is None:
        return JSONResponse(status_code=503, content={"detail": "database unavailable"})
    settings = manager.current
    if not settings.telegram_bot_token.strip() or not settings.telegram_chat_id.strip():
        return JSONResponse(
            status_code=400,
            content={"detail": "TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID chưa cấu hình"},
        )
    from app.services.telegram import enqueue_telegram_test

    async with session_factory() as session:
        row = await enqueue_telegram_test(session, settings)
    return JSONResponse(status_code=202, content={"id": row.id, "dedupe_key": row.dedupe_key})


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
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        snap = limiter.snapshot()
        lines.extend(
            [
                "# HELP pumpshort_rest_weight_used_total Weight REST đã dùng cửa sổ 60s",
                "# TYPE pumpshort_rest_weight_used_total gauge",
                f"pumpshort_rest_weight_used_total {snap['used']['total']}",
                "# HELP pumpshort_rest_weight_prod Weight production đã dùng",
                "# TYPE pumpshort_rest_weight_prod gauge",
                f"pumpshort_rest_weight_prod {snap['used']['prod']}",
                "# HELP pumpshort_rest_weight_reserve Weight reserve đã dùng",
                "# TYPE pumpshort_rest_weight_reserve gauge",
                f"pumpshort_rest_weight_reserve {snap['used']['reserve']}",
                "# HELP pumpshort_rest_weight_adhoc Weight ad-hoc đã dùng",
                "# TYPE pumpshort_rest_weight_adhoc gauge",
                f"pumpshort_rest_weight_adhoc {snap['used']['adhoc']}",
                "# HELP pumpshort_rest_ramp_active 1 nếu đang ramp sau ban",
                "# TYPE pumpshort_rest_ramp_active gauge",
                f"pumpshort_rest_ramp_active {flag(snap['ramp_active'])}",
            ]
        )
    state_store = getattr(request.app.state, "api_state_store", None)
    if state_store is not None:
        try:
            st = await state_store.get()
            remaining = max(0.0, (st.blocked_until_ms - _now_ms()) / 1000.0)
            lines.extend(
                [
                    "# HELP pumpshort_rest_blocked_remaining_seconds Thời gian còn bị ban REST",
                    "# TYPE pumpshort_rest_blocked_remaining_seconds gauge",
                    f"pumpshort_rest_blocked_remaining_seconds {remaining:.1f}",
                ]
            )
        except Exception:
            logger.warning("metrics api_state error", extra={"job": "metrics"})
    session_factory = getattr(database, "session_factory", None)
    if session_factory is not None:
        vn_day_start = (
            (_now_ms() + 7 * 3_600_000) // 86_400_000 * 86_400_000
            - 7 * 3_600_000
        )
        try:
            from sqlalchemy import exists as _exists

            async with session_factory() as session:
                signals_today = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(Signal)
                            .where(Signal.trigger_time >= vn_day_start)
                        )
                    )
                    or 0
                )
                trades_open = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(PaperTrade)
                            .where(PaperTrade.status.in_(("ARMED", "OPEN")))
                        )
                    )
                    or 0
                )
                now = _now_ms()
                day_start_utc = (now // 86_400_000) * 86_400_000
                ai_calls_today = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(SignalAnalysis)
                            .where(
                                SignalAnalysis.created_at >= day_start_utc,
                                SignalAnalysis.status.in_(("DONE", "FAILED")),
                            )
                        )
                    )
                    or 0
                )
                ai_failed = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(SignalAnalysis)
                            .where(
                                SignalAnalysis.created_at >= day_start_utc,
                                SignalAnalysis.status == "FAILED",
                            )
                        )
                    )
                    or 0
                )
                external_context_pending = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(Signal)
                            .where(
                                Signal.trigger_time >= now - 24 * 3_600_000,
                                ~_exists(
                                    select(ExternalSnapshot.id).where(
                                        ExternalSnapshot.signal_id == Signal.id,
                                        ExternalSnapshot.provider == "aggregate",
                                    )
                                ),
                            )
                        )
                    )
                    or 0
                )
                chat_calls_today = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(AiChatMessage)
                            .where(
                                AiChatMessage.role == "assistant",
                                AiChatMessage.created_at >= day_start_utc,
                            )
                        )
                    )
                    or 0
                )
                chat_tokens_total = int(
                    (
                        await session.scalar(
                            select(
                                func.coalesce(func.sum(AiChatMessage.tokens_in), 0)
                                + func.coalesce(func.sum(AiChatMessage.tokens_out), 0)
                            ).where(AiChatMessage.created_at >= day_start_utc)
                        )
                    )
                    or 0
                )
                chat_cost_usd = float(
                    (
                        await session.scalar(
                            select(func.coalesce(func.sum(AiChatMessage.cost_usd), 0.0)).where(
                                AiChatMessage.created_at >= day_start_utc
                            )
                        )
                    )
                    or 0.0
                )
                chat_tool_errors = int(
                    (
                        await session.scalar(
                            select(func.count())
                            .select_from(AiChatToolCall)
                            .where(AiChatToolCall.ok.is_(False))
                        )
                    )
                    or 0
                )
            lines.extend(
                [
                    "# HELP pumpshort_signals_today Số signal tạo hôm nay (giờ VN)",
                    "# TYPE pumpshort_signals_today gauge",
                    f"pumpshort_signals_today {signals_today}",
                    "# HELP pumpshort_trades_open Số paper trade ARMED/OPEN",
                    "# TYPE pumpshort_trades_open gauge",
                    f"pumpshort_trades_open {trades_open}",
                    "# HELP pumpshort_ai_calls_today Số lượt AI brief đã gọi hôm nay UTC",
                    "# TYPE pumpshort_ai_calls_today gauge",
                    f"pumpshort_ai_calls_today {ai_calls_today}",
                    "# HELP pumpshort_ai_failed Số lượt AI brief lỗi hôm nay UTC",
                    "# TYPE pumpshort_ai_failed gauge",
                    f"pumpshort_ai_failed {ai_failed}",
                    "# HELP pumpshort_external_context_pending Số signal 24h chưa có context aggregate",
                    "# TYPE pumpshort_external_context_pending gauge",
                    f"pumpshort_external_context_pending {external_context_pending}",
                    "# HELP pumpshort_ai_chat_calls_total Số lượt AI Chat đã trả lời hôm nay UTC",
                    "# TYPE pumpshort_ai_chat_calls_total gauge",
                    f"pumpshort_ai_chat_calls_total {chat_calls_today}",
                    "# HELP pumpshort_ai_chat_tokens_total Tổng token AI Chat hôm nay UTC",
                    "# TYPE pumpshort_ai_chat_tokens_total gauge",
                    f"pumpshort_ai_chat_tokens_total {chat_tokens_total}",
                    "# HELP pumpshort_ai_chat_cost_usd Chi phí AI Chat hôm nay UTC",
                    "# TYPE pumpshort_ai_chat_cost_usd gauge",
                    f"pumpshort_ai_chat_cost_usd {chat_cost_usd:.6f}",
                    "# HELP pumpshort_ai_chat_tool_errors_total Tổng số tool call AI Chat lỗi",
                    "# TYPE pumpshort_ai_chat_tool_errors_total gauge",
                    f"pumpshort_ai_chat_tool_errors_total {chat_tool_errors}",
                ]
            )
        except Exception as exc:
            logger.warning(
                "metrics db counts error",
                extra={"job": "metrics", "context": {"error": type(exc).__name__}},
            )
    service = getattr(request.app.state, "signal_context_service", None)
    external_service = getattr(service, "_external", None) if service is not None else None
    lines.extend(
        [
            "# HELP pumpshort_external_requests_total Số request provider external đã gọi",
            "# TYPE pumpshort_external_requests_total gauge",
            f"pumpshort_external_requests_total {int(getattr(external_service, 'requests_total', 0) or 0)}",
            "# HELP pumpshort_external_requests_failed Số request provider external lỗi",
            "# TYPE pumpshort_external_requests_failed gauge",
            f"pumpshort_external_requests_failed {int(getattr(external_service, 'requests_failed', 0) or 0)}",
        ]
    )
    return PlainTextResponse("\n".join(lines) + "\n")
