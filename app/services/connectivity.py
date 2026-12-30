"""Kiểm tra kết nối Binance REST/WS và Telegram (P0 bổ sung).

Dùng cho:
- Background task định kỳ (cache trong RAM).
- `GET /api/connectivity` (auth) để kiểm tra tươi.
- `/api/healthz` đọc cache tóm tắt (không gọi mạng).
- CLI: `python -m app.services.connectivity`.

Nguyên tắc: không bao giờ trả/log token/secret; lỗi được redact.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx
from websockets.asyncio.client import connect as ws_connect

from app.config import Settings
from app.logging_config import redact_text
from app.binance.ratelimit import RateLimiter
from app.binance.rest import (
    ApiStateUnavailable,
    BinanceBlockedError,
    BinanceHttpError,
    BinanceNetworkError,
    BinanceRestClient,
    MemoryApiStateStore,
    now_ms as binance_now_ms,
)

logger = logging.getLogger(__name__)

# Binance USDⓈ-M từ 2026-04-23 tách WS theo /public, /market, /private;
# !markPrice@arr@1s thuộc /market nên BINANCE_WS_BASE_URL phải kết thúc bằng /market.
MARK_PRICE_WS_PATH = "/ws/!markPrice@arr@1s"
MAX_WS_MESSAGE_BYTES = 8 * 1024 * 1024


def _now_ms() -> int:
    return int(time.time() * 1000)


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def _redact_text(text: str, secrets: list[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "***")
            # Phòng trường hợp exception chứa token dạng URL-encoded (%3A).
            redacted = redacted.replace(secret.replace(":", "%3A"), "***")
    return redact_text(redacted)[:500]


def _safe_error(exc: Exception, secrets: list[str]) -> str:
    return _redact_text(f"{type(exc).__name__}: {exc}", secrets)


def _safe_description(data: Any) -> str | None:
    if isinstance(data, dict):
        description = data.get("description")
        if isinstance(description, str):
            return description[:300]
    return None


class ConnectivityService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        http_transport: httpx.AsyncBaseTransport | None = None,
        rest_client: BinanceRestClient | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._http_transport = http_transport
        self._cache: dict[str, Any] | None = None
        self._lock = asyncio.Lock()
        if rest_client is None:
            # Đường test/CLI tối giản: vẫn đi qua Gateway (không gọi fapi trực tiếp).
            limiter = RateLimiter(settings_provider, clock=lambda: binance_now_ms())
            store = MemoryApiStateStore()
            rest_client = BinanceRestClient(
                settings_provider,
                limiter,
                store,
                transport=http_transport,
                retry_delays=(0.0, 0.0, 0.0) if http_transport is not None else (0.5, 1.5, 4.0),
                worker="connectivity",
            )
        self._rest_client = rest_client

    def _client(self, timeout: float) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "follow_redirects": False,
        }
        if self._http_transport is not None:
            kwargs["transport"] = self._http_transport
        return httpx.AsyncClient(**kwargs)

    async def check_binance_rest(self) -> dict[str, Any]:
        settings = self._settings_provider()
        secrets = [settings.binance_api_key, settings.binance_api_secret]
        started = time.perf_counter()
        try:
            data = await self._rest_client.get_time()
            latency_ms = _elapsed_ms(started)
            server_time = data.get("serverTime") if isinstance(data, dict) else None
            ok = isinstance(server_time, int)
            detail = (
                f"HTTP 200, serverTime={server_time}"
                if ok
                else "HTTP 200, invalid /time payload"
            )
            return {
                "ok": ok,
                "latency_ms": latency_ms,
                "http_status": 200,
                "server_time_ms": server_time if isinstance(server_time, int) else None,
                "detail": _redact_text(detail, secrets),
            }
        except BinanceBlockedError as exc:
            return {
                "ok": False,
                "latency_ms": _elapsed_ms(started),
                "http_status": None,
                "server_time_ms": None,
                "blocked_until_ms": exc.blocked_until_ms,
                "blocked_reason": exc.reason,
                "detail": f"blocked ({exc.reason}) remaining={exc.remaining_ms / 1000:.1f}s",
            }
        except BinanceHttpError as exc:
            return {
                "ok": False,
                "latency_ms": _elapsed_ms(started),
                "http_status": exc.status_code,
                "server_time_ms": None,
                "detail": _redact_text(
                    f"HTTP {exc.status_code}, {exc}", secrets
                ),
            }
        except BinanceNetworkError as exc:
            return {
                "ok": False,
                "latency_ms": _elapsed_ms(started),
                "http_status": None,
                "server_time_ms": None,
                "detail": _safe_error(exc, secrets),
            }
        except ApiStateUnavailable as exc:
            return {
                "ok": False,
                "latency_ms": _elapsed_ms(started),
                "http_status": None,
                "server_time_ms": None,
                "detail": f"api_state unavailable (fail-closed): {type(exc).__name__}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "latency_ms": _elapsed_ms(started),
                "http_status": None,
                "server_time_ms": None,
                "detail": _safe_error(exc, secrets),
            }

    async def check_binance_ws(self) -> dict[str, Any]:
        settings = self._settings_provider()
        timeout = settings.connectivity_timeout_sec
        ws_url = f"{settings.binance_ws_base_url.rstrip('/')}{MARK_PRICE_WS_PATH}"
        secrets = [settings.binance_api_key, settings.binance_api_secret]
        started = time.perf_counter()
        connected = False
        try:
            async with ws_connect(
                ws_url,
                open_timeout=timeout,
                close_timeout=1,
                max_size=MAX_WS_MESSAGE_BYTES,
            ) as websocket:
                connected = True
                try:
                    raw = await asyncio.wait_for(websocket.recv(), timeout=timeout)
                except asyncio.TimeoutError:
                    return {
                        "ok": False,
                        "connected": True,
                        "latency_ms": _elapsed_ms(started),
                        "symbols_received": None,
                        "detail": (
                            f"WS handshake OK but no data message within {timeout:.1f}s "
                            f"({MARK_PRICE_WS_PATH})"
                        ),
                    }
            latency_ms = _elapsed_ms(started)
            payload = json.loads(raw)
            items = payload if isinstance(payload, list) else [payload]
            valid_items = [
                item
                for item in items
                if isinstance(item, dict) and "s" in item and "p" in item
            ]
            ok = len(valid_items) > 0
            return {
                "ok": ok,
                "connected": True,
                "latency_ms": latency_ms,
                "symbols_received": len(valid_items),
                "detail": (
                    f"received {len(valid_items)} markPrice symbols"
                    if ok
                    else "WS connected but message has no markPrice symbols"
                ),
            }
        except Exception as exc:
            return {
                "ok": False,
                "connected": connected,
                "latency_ms": _elapsed_ms(started),
                "symbols_received": None,
                "detail": _safe_error(exc, secrets),
            }

    async def check_telegram(self) -> dict[str, Any]:
        settings = self._settings_provider()
        token = settings.telegram_bot_token.strip()
        chat_id = settings.telegram_chat_id.strip()
        base = settings.telegram_api_base_url.rstrip("/")
        timeout = settings.connectivity_timeout_sec
        if not token:
            return {
                "ok": None,
                "configured": False,
                "token_ok": None,
                "chat_configured": bool(chat_id),
                "chat_ok": None,
                "bot_username": None,
                "chat_type": None,
                "detail": "not configured (TELEGRAM_BOT_TOKEN empty)",
            }

        secrets = [token]
        started = time.perf_counter()
        result: dict[str, Any] = {
            "ok": False,
            "configured": True,
            "token_ok": False,
            "chat_configured": bool(chat_id),
            "chat_ok": None,
            "bot_username": None,
            "chat_type": None,
            "detail": "",
        }
        try:
            async with self._client(timeout) as client:
                me_response = await client.get(f"{base}/bot{token}/getMe")
                me_data: Any = None
                try:
                    me_data = me_response.json()
                except ValueError:
                    me_data = None
                if me_response.status_code != 200 or not (
                    isinstance(me_data, dict) and me_data.get("ok") is True
                ):
                    description = _safe_description(me_data) or "invalid response"
                    result["detail"] = _redact_text(
                        f"getMe failed: HTTP {me_response.status_code} {description}",
                        secrets,
                    )
                    result["latency_ms"] = _elapsed_ms(started)
                    return result

                bot_result = me_data.get("result") if isinstance(me_data, dict) else {}
                if isinstance(bot_result, dict):
                    result["bot_username"] = bot_result.get("username")
                result["token_ok"] = True

                if not chat_id:
                    result["ok"] = True
                    result["detail"] = "bot token OK; TELEGRAM_CHAT_ID not configured"
                    result["latency_ms"] = _elapsed_ms(started)
                    return result

                chat_response = await client.get(
                    f"{base}/bot{token}/getChat", params={"chat_id": chat_id}
                )
                chat_data: Any = None
                try:
                    chat_data = chat_response.json()
                except ValueError:
                    chat_data = None
                chat_ok = chat_response.status_code == 200 and isinstance(
                    chat_data, dict
                ) and chat_data.get("ok") is True
                result["chat_ok"] = chat_ok
                result["ok"] = chat_ok
                if chat_ok and isinstance(chat_data, dict):
                    chat_result = chat_data.get("result")
                    if isinstance(chat_result, dict):
                        result["chat_type"] = chat_result.get("type")
                    result["detail"] = "bot token OK; getChat OK"
                else:
                    description = _safe_description(chat_data) or "invalid response"
                    result["detail"] = _redact_text(
                        f"getChat failed: HTTP {chat_response.status_code} {description}",
                        secrets,
                    )
                result["latency_ms"] = _elapsed_ms(started)
                return result
        except Exception as exc:
            result["ok"] = False
            result["detail"] = _safe_error(exc, secrets)
            result["latency_ms"] = _elapsed_ms(started)
            return result

    async def check_all(self) -> dict[str, Any]:
        async with self._lock:
            rest, ws, telegram = await asyncio.gather(
                self.check_binance_rest(),
                self.check_binance_ws(),
                self.check_telegram(),
            )
            result = {
                "checked_at": _now_ms(),
                "binance_rest": rest,
                "binance_ws": ws,
                "telegram": telegram,
            }
            self._cache = result
            return copy.deepcopy(result)

    def get_cached(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._cache)

    def health_summary(self) -> dict[str, Any]:
        cached = self._cache
        if cached is None:
            return {
                "status": "pending",
                "checked_at": None,
                "age_s": None,
                "binance_rest_ok": None,
                "binance_ws_ok": None,
                "telegram_ok": None,
            }
        checked_at = cached.get("checked_at")
        age_s = (
            round((_now_ms() - checked_at) / 1000, 1)
            if isinstance(checked_at, int)
            else None
        )
        rest_ok = bool(cached.get("binance_rest", {}).get("ok"))
        ws_ok = bool(cached.get("binance_ws", {}).get("ok"))
        telegram = cached.get("telegram", {})
        telegram_ok = telegram.get("ok")
        status = "ok" if rest_ok and ws_ok and telegram_ok is not False else "degraded"
        return {
            "status": status,
            "checked_at": checked_at,
            "age_s": age_s,
            "binance_rest_ok": rest_ok,
            "binance_ws_ok": ws_ok,
            "telegram_ok": telegram_ok,
        }

    async def periodic_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                result = await self.check_all()
                logger.info(
                    "Connectivity check completed",
                    extra={
                        "job": "connectivity",
                        "context": self.health_summary()
                        | {"checked_at": result.get("checked_at")},
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Connectivity check crashed unexpectedly",
                    extra={"job": "connectivity"},
                )
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._settings_provider().connectivity_cache_sec,
                )
            except asyncio.TimeoutError:
                continue


async def _cli_main() -> tuple[int, dict[str, Any]]:
    from app.db import Database
    from app.binance.rest import DBApiStateStore

    settings = Settings()
    db = Database(settings)
    limiter = RateLimiter(lambda: settings, clock=lambda: binance_now_ms())
    rest_client = BinanceRestClient(
        lambda: settings,
        limiter,
        DBApiStateStore(db.session_factory),
        worker="cli",
    )
    service = ConnectivityService(lambda: settings, rest_client=rest_client)
    try:
        result = await service.check_all()
    finally:
        await rest_client.aclose()
        await db.close()
    ok = (
        bool(result["binance_rest"].get("ok"))
        and bool(result["binance_ws"].get("ok"))
        and result["telegram"].get("ok") is not False
    )
    return (0 if ok else 1), result


def main() -> int:
    exit_code, result = asyncio.run(_cli_main())
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
