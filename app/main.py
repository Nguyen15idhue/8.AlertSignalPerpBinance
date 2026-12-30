"""FastAPI app skeleton (P0).

1 process / 1 uvicorn worker:
- HTTP Basic Auth cho toàn bộ UI/API, miễn `/api/healthz`.
- `/api/healthz` kiểm tra DB + tóm tắt connectivity cache.
- `/api/connectivity` kiểm tra tươi Binance REST/WS + Telegram (cần auth).
- Background tasks: hot-reload app_settings mỗi 10s, connectivity check định kỳ.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.api.routes import router
from app.api.ui_ws import LiveBroadcaster
from app.config import (
    ROOT_DIR,
    Settings,
    SettingsManager,
    config_hot_reload_loop,
)
from app.db import Database, load_settings_overrides
from app.logging_config import configure_logging
from app.services.connectivity import ConnectivityService
from app.services.account import (
    AccountService,
    ReadOnlyAccountClient,
    SqlAccountRepository,
)
from app.services.ai_client import OpenCodeClient
from app.services.ai_chat import AiChatService, ChatToolbox, SqlChatRepository
from app.services.analysis import (
    SignalContextService,
    SignalContextWorker,
    SqlAnalysisRepository,
)
from app.services.digest import daily_digest_loop
from app.services.external_data import (
    CoinPaprikaAdapter,
    DexScreenerAdapter,
    ExternalDataService,
    ExternalHttpClient,
    ExternalRateLimiter,
)
from app.services.housekeeping import (
    HousekeepingService,
    SqlHousekeepingRepository,
    SystemHealthMonitor,
    health_monitor_loop,
    housekeeping_loop,
)
from app.services.outcomes import OutcomeService, SqlOutcomeRepository
from app.services.paper import PaperEngine, SqlPaperRepository
from app.binance.ratelimit import RateLimiter
from app.binance.rest import BinanceRestClient, DBApiStateStore, now_ms as binance_now_ms
from app.binance.ws import FundingInfoService, MarkPriceStore, MarkPriceStream
from app.services.live import build_live_payload, load_universe_rows
from app.services.poller import KlinePoller, SqlKlineRepository
from app.services.signals import SignalEngine, SqlSignalRepository
from app.services.telegram import TelegramOutbox, format_pump_message
from app.services.token_info import TokenInfoService
from app.services.universe import (
    EXCHANGE_INFO_REFRESH_HOURS,
    UNIVERSE_REFRESH_SEC,
    UniverseService,
)

WEB_DIR = ROOT_DIR / "app" / "web"
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"
CONFIG_HOT_RELOAD_INTERVAL_SEC = 10.0


def _parse_basic_auth(header_value: str | None) -> tuple[str, str] | None:
    if not header_value:
        return None
    scheme, sep, token = header_value.partition(" ")
    if not sep or scheme.lower() != "basic" or not token.strip():
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    if ":" not in decoded:
        return None
    username, password = decoded.split(":", 1)
    return username, password


def credentials_valid(
    header_value: str | None, expected_username: str, expected_password: str
) -> bool:
    parsed = _parse_basic_auth(header_value)
    if parsed is None:
        return False
    username, password = parsed
    user_ok = hmac.compare_digest(
        username.encode("utf-8"), expected_username.encode("utf-8")
    )
    password_ok = hmac.compare_digest(
        password.encode("utf-8"), expected_password.encode("utf-8")
    )
    return bool(user_ok and password_ok)


def _install_auth_middleware(app: FastAPI, manager: SettingsManager) -> None:
    def _with_headers(response: Any) -> Any:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.middleware("http")
    async def basic_auth_middleware(request: Request, call_next: Any) -> Any:
        if request.url.path == "/api/healthz":
            return _with_headers(await call_next(request))
        current = manager.current
        if not credentials_valid(
            request.headers.get("authorization"),
            current.web_username,
            current.web_password,
        ):
            await asyncio.sleep(0.05)
            logging.getLogger(__name__).warning(
                "Basic auth failed",
                extra={
                    "job": "auth",
                    "context": {"path": request.url.path, "client": getattr(request.client, "host", None)},
                },
            )
            return _with_headers(
                JSONResponse(
                    status_code=401,
                    content={"detail": "Not authenticated"},
                    headers={"WWW-Authenticate": 'Basic realm="Pump-Short Radar"'},
                )
            )
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/"):
            # CSRF defense: browser cross-site form không thể set header tùy chỉnh này.
            if request.headers.get("x-radar-request") != "web":
                return _with_headers(
                    JSONResponse(
                        status_code=403,
                        content={"detail": "Thiếu header X-Radar-Request: web"},
                    )
                )
        return _with_headers(await call_next(request))


def create_app(
    settings: Settings | None = None,
    *,
    database: Any | None = None,
    connectivity: ConnectivityService | None = None,
    rest_client: BinanceRestClient | None = None,
    start_background: bool = True,
) -> FastAPI:
    """Factory để test có thể inject fake DB/connectivity và tắt background tasks."""
    settings = settings or Settings()
    manager = SettingsManager(settings)
    db: Any = database if database is not None else Database(settings)
    owns_rest_client = False
    api_state_store: Any | None = None
    rate_limiter: RateLimiter | None = None
    if rest_client is None and hasattr(db, "session_factory"):
        api_state_store = DBApiStateStore(db.session_factory)
        rate_limiter = RateLimiter(
            lambda: manager.current, clock=lambda: binance_now_ms()
        )
        rest_client = BinanceRestClient(
            lambda: manager.current,
            rate_limiter,
            api_state_store,
            worker="app",
        )
        owns_rest_client = True
    connectivity_service = connectivity or ConnectivityService(
        lambda: manager.current, rest_client=rest_client
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(manager.current.log_level)
        log = logging.getLogger(__name__)
        log.info(
            "Starting Pump-Short Radar",
            extra={
                "job": "startup",
                "context": {"start_background": start_background},
            },
        )
        tasks: list[asyncio.Task[Any]] = []
        stop_event = asyncio.Event()
        if start_background:
            await db.wait_ready()
            manager.set_override_loader(
                lambda: load_settings_overrides(db.session_factory)
            )
            await manager.reload()
            tasks.append(
                asyncio.create_task(
                    config_hot_reload_loop(manager, CONFIG_HOT_RELOAD_INTERVAL_SEC),
                    name="config_hot_reload",
                )
            )
            tasks.append(
                asyncio.create_task(
                    connectivity_service.periodic_loop(stop_event),
                    name="connectivity_periodic",
                )
            )
            if hasattr(db, "session_factory"):
                tasks.append(
                    asyncio.create_task(
                        daily_digest_loop(
                            lambda: manager.current,
                            db.session_factory,
                            stop_event,
                        ),
                        name="daily_digest",
                    )
                )
            if rest_client is not None and hasattr(db, "session_factory"):
                live_store = MarkPriceStore()
                ws_stream = MarkPriceStream(lambda: manager.current, live_store)
                funding_service = FundingInfoService(
                    lambda: manager.current, rest_client
                )
                universe_service = UniverseService(
                    lambda: manager.current, db.session_factory, rest_client
                )
                token_service = TokenInfoService(
                    lambda: manager.current, db.session_factory
                )
                signal_engine = SignalEngine(
                    lambda: manager.current,
                    SqlSignalRepository(db.session_factory),
                    mark_store=live_store,
                    message_formatter=lambda sig: format_pump_message(
                        sig, public_base_url=manager.current.public_base_url
                    ),
                )
                telegram_outbox = TelegramOutbox(
                    lambda: manager.current, db.session_factory
                )
                outcome_service = OutcomeService(
                    lambda: manager.current,
                    SqlOutcomeRepository(db.session_factory),
                )
                paper_engine = PaperEngine(
                    lambda: manager.current,
                    SqlPaperRepository(db.session_factory),
                    mark_store=live_store,
                    funding_info=funding_service,
                )
                account_client = None
                account_service = None
                if rate_limiter is not None:
                    account_client = ReadOnlyAccountClient(
                        lambda: manager.current,
                        rate_limiter,
                        state_store=api_state_store,
                    )
                    account_service = AccountService(
                        lambda: manager.current,
                        account_client,
                        SqlAccountRepository(db.session_factory),
                    )
                broadcaster: LiveBroadcaster = app.state.broadcaster

                async def _on_closed_bars(symbol: str, bars: list[dict[str, Any]]) -> None:
                    results = await signal_engine.handle_closed_bars(symbol, bars)
                    for res in results:
                        if res.get("signal"):
                            broadcaster.publish(
                                {
                                    "type": "signal",
                                    "data": {
                                        "symbol": res.get("symbol"),
                                        "signal_id": res.get("signal_id"),
                                        "trigger_time": res.get("trigger_time"),
                                        "alert_status": res.get("alert_status"),
                                        "score": res.get("score"),
                                    },
                                }
                            )

                poller = KlinePoller(
                    lambda: manager.current,
                    rest_client,
                    SqlKlineRepository(db.session_factory),
                    on_closed_bars=_on_closed_bars,
                )
                app.state.live_store = live_store
                app.state.ws_stream = ws_stream
                app.state.funding_service = funding_service
                app.state.universe_service = universe_service
                app.state.token_info_service = token_service
                app.state.signal_engine = signal_engine
                app.state.telegram_outbox = telegram_outbox
                app.state.outcome_service = outcome_service
                app.state.paper_engine = paper_engine
                app.state.account_service = account_service
                hk_repo = SqlHousekeepingRepository(db.session_factory)
                hk_service = HousekeepingService(
                    lambda: manager.current, hk_repo
                )
                health_monitor = SystemHealthMonitor(
                    lambda: manager.current,
                    hk_repo,
                    live_store=live_store,
                    api_state_store=api_state_store,
                )
                app.state.housekeeping_service = hk_service
                app.state.health_monitor = health_monitor
                ext_limiter = ExternalRateLimiter(lambda: manager.current)
                ext_http = ExternalHttpClient(lambda: manager.current, ext_limiter)
                ext_coinpaprika = CoinPaprikaAdapter(
                    lambda: manager.current, ext_http
                )
                ext_dexscreener = DexScreenerAdapter(
                    lambda: manager.current, ext_http
                )
                analysis_repo = SqlAnalysisRepository(db.session_factory)
                external_service = ExternalDataService(
                    lambda: manager.current,
                    analysis_repo,
                    coinpaprika=ext_coinpaprika,
                    dexscreener=ext_dexscreener,
                )
                ai_client = OpenCodeClient(lambda: manager.current)
                signal_context_service = SignalContextService(
                    lambda: manager.current,
                    analysis_repo,
                    external_service,
                    ai_client=ai_client,
                )
                signal_context_worker = SignalContextWorker(
                    lambda: manager.current,
                    signal_context_service,
                    analysis_repo,
                    housekeeping_repo=hk_repo,
                )
                app.state.signal_context_service = signal_context_service
                app.state.signal_context_worker = signal_context_worker
                chat_toolbox = ChatToolbox(
                    lambda: manager.current,
                    db.session_factory,
                    live_store=live_store,
                    rest_client=rest_client,
                    external_adapters={
                        "coinpaprika": ext_coinpaprika,
                        "dexscreener": ext_dexscreener,
                    },
                )
                app.state.ai_chat_service = AiChatService(
                    lambda: manager.current,
                    SqlChatRepository(db.session_factory),
                    chat_toolbox,
                    ai_client=ai_client,
                )
                app.state.poller = poller
                app.state.poller_status = "running"

                async def _funding_loop() -> None:
                    while not stop_event.is_set():
                        try:
                            await funding_service.refresh_if_due()
                        except Exception:
                            logging.getLogger(__name__).exception(
                                "Funding info loop error",
                                extra={"job": "funding_info"},
                            )
                        try:
                            await asyncio.wait_for(stop_event.wait(), timeout=600)
                        except asyncio.TimeoutError:
                            continue

                async def _universe_loop() -> None:
                    log = logging.getLogger(__name__)
                    last_exchange_info = 0
                    while not stop_event.is_set():
                        now = binance_now_ms()
                        try:
                            if (
                                last_exchange_info == 0
                                or now - last_exchange_info
                                >= EXCHANGE_INFO_REFRESH_HOURS * 3_600_000
                            ):
                                await universe_service.refresh_exchange_info()
                                last_exchange_info = now
                            await token_service.refresh(
                                mark_prices=live_store.mark_prices()
                            )
                            await universe_service.refresh_ticker()
                            await universe_service.evaluate_universe(
                                mark_prices=live_store.mark_prices()
                            )
                        except Exception:
                            log.exception(
                                "Universe loop error",
                                extra={"job": "universe"},
                            )
                        try:
                            await asyncio.wait_for(
                                stop_event.wait(),
                                timeout=UNIVERSE_REFRESH_SEC,
                            )
                        except asyncio.TimeoutError:
                            continue

                tasks.append(
                    asyncio.create_task(
                        ws_stream.run(stop_event), name="ws_markprice"
                    )
                )
                tasks.append(
                    asyncio.create_task(_funding_loop(), name="funding_info")
                )
                tasks.append(
                    asyncio.create_task(_universe_loop(), name="universe_refresh")
                )
                tasks.append(
                    asyncio.create_task(poller.run(stop_event), name="poller")
                )
                tasks.append(
                    asyncio.create_task(
                        poller.run_backfill_worker(stop_event),
                        name="poller_backfill",
                    )
                )
                async def _live_loop() -> None:
                    log = logging.getLogger(__name__)
                    cached_rows: list[Any] | None = None
                    rows_loaded_at = 0.0
                    while not stop_event.is_set():
                        try:
                            if broadcaster.snapshot_client_count > 0:
                                now_mono = time.monotonic()
                                # Universe ít đổi: đọc DB mỗi 5s thay vì mỗi giây.
                                if cached_rows is None or now_mono - rows_loaded_at >= 5.0:
                                    cached_rows = await load_universe_rows(db)
                                    rows_loaded_at = now_mono
                                payload = await build_live_payload(
                                    db,
                                    live_store,
                                    poller,
                                    manager.current,
                                    rows=cached_rows,
                                    slim=True,
                                )
                                broadcaster.publish(
                                    {
                                        "type": "snapshot",
                                        "time_ms": binance_now_ms(),
                                        "data": payload,
                                    }
                                )
                        except Exception:
                            log.exception(
                                "Live broadcast loop error",
                                extra={"job": "ws_live"},
                            )
                        try:
                            await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue

                async def _outcome_loop() -> None:
                    log = logging.getLogger(__name__)
                    while not stop_event.is_set():
                        try:
                            await outcome_service.process_pending()
                        except Exception:
                            log.exception(
                                "Outcome loop error", extra={"job": "outcome"}
                            )
                        try:
                            await asyncio.wait_for(stop_event.wait(), timeout=10.0)
                        except asyncio.TimeoutError:
                            continue

                tasks.append(
                    asyncio.create_task(
                        telegram_outbox.run(stop_event), name="telegram_outbox"
                    )
                )
                tasks.append(
                    asyncio.create_task(_live_loop(), name="live_broadcast")
                )
                tasks.append(
                    asyncio.create_task(_outcome_loop(), name="outcome_evaluator")
                )
                tasks.append(
                    asyncio.create_task(
                        paper_engine.run(stop_event), name="paper_engine"
                    )
                )
                tasks.append(
                    asyncio.create_task(
                        housekeeping_loop(
                            hk_service, lambda: manager.current, stop_event
                        ),
                        name="housekeeping",
                    )
                )
                tasks.append(
                    asyncio.create_task(
                        health_monitor_loop(
                            health_monitor, lambda: manager.current, stop_event
                        ),
                        name="health_monitor",
                    )
                )
                tasks.append(
                    asyncio.create_task(
                        signal_context_worker.run(stop_event),
                        name="signal_context",
                    )
                )
                if account_service is not None:
                    tasks.append(
                        asyncio.create_task(
                            account_service.run(stop_event), name="account_sync"
                        )
                    )
                app.state.account_client = account_client
        app.state.tasks = tasks
        app.state.stop_event = stop_event
        try:
            yield
        finally:
            stop_event.set()
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await db.close()
            account_client_obj = getattr(app.state, "account_client", None)
            if account_client_obj is not None:
                try:
                    await account_client_obj.aclose()
                except Exception:
                    pass
            if owns_rest_client and rest_client is not None:
                await rest_client.aclose()
            log.info("Stopped Pump-Short Radar", extra={"job": "shutdown"})

    app = FastAPI(
        title="Pump-Short Radar",
        version="0.1.0-p0",
        lifespan=lifespan,
    )
    app.state.settings_manager = manager
    app.state.database = db
    app.state.connectivity = connectivity_service
    app.state.rest_client = rest_client
    app.state.api_state_store = api_state_store
    app.state.rate_limiter = rate_limiter
    app.state.live_store = None
    app.state.poller = None
    app.state.account_service = None
    app.state.signal_context_service = None
    app.state.ai_chat_service = None
    app.state.broadcaster = LiveBroadcaster()
    app.state.templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    _install_auth_middleware(app, manager)
    app.include_router(router)
    return app


app = create_app()
