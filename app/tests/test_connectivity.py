from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from websockets.asyncio.server import serve

from app.config import ROOT_DIR, Settings
from app.services.connectivity import ConnectivityService

ENV_EXAMPLE = ROOT_DIR / ".env.example"
FAKE_TOKEN = "123456:FAKE_TELEGRAM_SECRET"
FAKE_CHAT_ID = "-1001234567890"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def test_default_ws_base_url_uses_market_route():
    settings = make_settings()
    assert settings.binance_ws_base_url == "wss://fstream.binance.com/market"
    assert (
        f"{settings.binance_ws_base_url.rstrip('/')}/ws/!markPrice@arr@1s"
        == "wss://fstream.binance.com/market/ws/!markPrice@arr@1s"
    )


@pytest.mark.asyncio
async def test_binance_rest_success_and_failure():
    settings = make_settings(binance_fapi_base_url="https://fapi.test")

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/fapi/v1/time"
        return httpx.Response(200, json={"serverTime": 1790000000000})

    service = ConnectivityService(
        lambda: settings, http_transport=httpx.MockTransport(ok_handler)
    )
    result = await service.check_binance_rest()
    assert result["ok"] is True
    assert result["server_time_ms"] == 1790000000000
    assert result["latency_ms"] >= 0

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    service_fail = ConnectivityService(
        lambda: settings, http_transport=httpx.MockTransport(fail_handler)
    )
    failed = await service_fail.check_binance_rest()
    assert failed["ok"] is False
    assert failed["http_status"] == 503

    def raise_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot connect")

    service_err = ConnectivityService(
        lambda: settings, http_transport=httpx.MockTransport(raise_handler)
    )
    errored = await service_err.check_binance_rest()
    assert errored["ok"] is False
    assert "ConnectError" in errored["detail"]


@pytest.mark.asyncio
async def test_binance_ws_success_and_failure():
    async def handler(websocket):
        await websocket.send(
            json.dumps(
                [
                    {"s": "BTCUSDT", "p": "100.0", "i": "99.9", "r": "0.0001", "T": 1},
                    {"s": "ETHUSDT", "p": "10.0", "i": "10.0", "r": "0", "T": 1},
                ]
            )
        )
        await asyncio.sleep(0.1)

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = make_settings(
            binance_ws_base_url=f"ws://127.0.0.1:{port}",
            connectivity_timeout_sec=3,
        )
        service = ConnectivityService(lambda: settings)
        result = await service.check_binance_ws()

    assert result["ok"] is True
    assert result["connected"] is True
    assert result["symbols_received"] == 2
    assert result["latency_ms"] >= 0

    # Server đã đóng -> port không còn listen -> fail, không raise
    failed = await service.check_binance_ws()
    assert failed["ok"] is False
    assert failed["connected"] is False
    assert failed["detail"]


def _telegram_transport(token: str, chat_id: str, *, get_me_ok=True, get_chat_ok=True):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/bot{token}/getMe":
            if not get_me_ok:
                return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
            return httpx.Response(
                200, json={"ok": True, "result": {"username": "pump_radar_bot"}}
            )
        if path == f"/bot{token}/getChat":
            assert request.url.params.get("chat_id") == chat_id
            if not get_chat_ok:
                return httpx.Response(
                    400, json={"ok": False, "description": "Bad Request: chat not found"}
                )
            return httpx.Response(
                200, json={"ok": True, "result": {"type": "channel"}}
            )
        return httpx.Response(404, json={"ok": False})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_telegram_not_configured_is_skipped():
    settings = make_settings(telegram_bot_token="", telegram_chat_id="")
    service = ConnectivityService(
        lambda: settings, http_transport=httpx.MockTransport(lambda request: None)
    )
    result = await service.check_telegram()
    assert result["ok"] is None
    assert result["configured"] is False
    assert result["token_ok"] is None


@pytest.mark.asyncio
async def test_telegram_token_and_chat_ok_without_leaking_token():
    settings = make_settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_chat_id=FAKE_CHAT_ID,
        telegram_api_base_url="https://tg.test",
    )
    service = ConnectivityService(
        lambda: settings,
        http_transport=_telegram_transport(FAKE_TOKEN, FAKE_CHAT_ID),
    )
    result = await service.check_telegram()
    assert result["ok"] is True
    assert result["token_ok"] is True
    assert result["chat_ok"] is True
    assert result["bot_username"] == "pump_radar_bot"
    assert result["chat_type"] == "channel"
    assert FAKE_TOKEN not in json.dumps(result)


@pytest.mark.asyncio
async def test_telegram_token_only_and_token_invalid():
    token_only = make_settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_chat_id="",
        telegram_api_base_url="https://tg.test",
    )
    service = ConnectivityService(
        lambda: token_only,
        http_transport=_telegram_transport(FAKE_TOKEN, FAKE_CHAT_ID),
    )
    result = await service.check_telegram()
    assert result["ok"] is True
    assert result["token_ok"] is True
    assert result["chat_configured"] is False
    assert result["chat_ok"] is None

    invalid = make_settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_chat_id=FAKE_CHAT_ID,
        telegram_api_base_url="https://tg.test",
    )
    service_invalid = ConnectivityService(
        lambda: invalid,
        http_transport=_telegram_transport(
            FAKE_TOKEN, FAKE_CHAT_ID, get_me_ok=False
        ),
    )
    failed = await service_invalid.check_telegram()
    assert failed["ok"] is False
    assert failed["token_ok"] is False
    assert FAKE_TOKEN not in json.dumps(failed)


@pytest.mark.asyncio
async def test_telegram_exception_never_leaks_token():
    settings = make_settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_chat_id=FAKE_CHAT_ID,
        telegram_api_base_url="https://tg.test",
    )

    def raise_with_url(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}")

    service = ConnectivityService(
        lambda: settings, http_transport=httpx.MockTransport(raise_with_url)
    )
    result = await service.check_telegram()
    assert result["ok"] is False
    serialized = json.dumps(result)
    assert FAKE_TOKEN not in serialized
    assert FAKE_TOKEN.replace(":", "%3A") not in serialized
    assert "ABCDEF" not in serialized
    assert result["chat_type"] is None


@pytest.mark.asyncio
async def test_telegram_chat_failure():
    settings = make_settings(
        telegram_bot_token=FAKE_TOKEN,
        telegram_chat_id=FAKE_CHAT_ID,
        telegram_api_base_url="https://tg.test",
    )
    service = ConnectivityService(
        lambda: settings,
        http_transport=_telegram_transport(
            FAKE_TOKEN, FAKE_CHAT_ID, get_chat_ok=False
        ),
    )
    result = await service.check_telegram()
    assert result["ok"] is False
    assert result["token_ok"] is True
    assert result["chat_ok"] is False


@pytest.mark.asyncio
async def test_check_all_and_health_summary():
    async def ws_handler(websocket):
        await websocket.send(json.dumps([{"s": "BTCUSDT", "p": "100"}]))
        await asyncio.sleep(0.1)

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": 1})
        if request.url.path == f"/bot{FAKE_TOKEN}/getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "bot"}})
        if request.url.path == f"/bot{FAKE_TOKEN}/getChat":
            return httpx.Response(200, json={"ok": True, "result": {"type": "private"}})
        return httpx.Response(404, json={"ok": False})

    async with serve(ws_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = make_settings(
            binance_fapi_base_url="https://fapi.test",
            binance_ws_base_url=f"ws://127.0.0.1:{port}",
            telegram_api_base_url="https://tg.test",
            telegram_bot_token=FAKE_TOKEN,
            telegram_chat_id=FAKE_CHAT_ID,
        )
        service = ConnectivityService(
            lambda: settings, http_transport=httpx.MockTransport(http_handler)
        )
        assert service.get_cached() is None
        assert service.health_summary()["status"] == "pending"
        result = await service.check_all()

    assert result["checked_at"] is not None
    assert result["binance_rest"]["ok"] is True
    assert result["binance_ws"]["ok"] is True
    assert result["telegram"]["ok"] is True
    cached = service.get_cached()
    assert cached is not None
    summary = service.health_summary()
    assert summary["status"] == "ok"
    assert summary["binance_rest_ok"] is True
    assert summary["binance_ws_ok"] is True
    assert summary["telegram_ok"] is True
    assert summary["age_s"] is not None
