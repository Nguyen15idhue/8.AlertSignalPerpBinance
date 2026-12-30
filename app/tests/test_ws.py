from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from app.binance.ws import (
    FundingInfoService,
    MarkPriceStore,
    MarkPriceStream,
    parse_funding_info,
    parse_mark_price_message,
)
from app.config import ROOT_DIR, Settings

ENV_EXAMPLE = ROOT_DIR / ".env.example"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def test_parse_mark_price_message_valid_and_tolerant():
    raw = json.dumps(
        [
            {"s": "BTCUSDT", "p": "100.5", "i": "100.0", "r": "0.0001", "T": 1700000000000},
            {"s": "BAD", "p": "abc", "i": "1", "r": "0", "T": 1},
            {"p": "1", "i": "1"},
            "not-a-dict",
        ]
    )
    prices = parse_mark_price_message(raw, received_at_ms=1000)
    assert len(prices) == 1
    p = prices[0]
    assert p.symbol == "BTCUSDT"
    assert p.mark == 100.5 and p.index == 100.0
    assert p.funding_rate == 0.0001
    assert p.next_funding_time_ms == 1700000000000
    assert p.basis_pct == pytest.approx((100.5 / 100.0 - 1) * 100)
    assert parse_mark_price_message("not json", received_at_ms=1) == []
    assert parse_mark_price_message({"s": "X", "p": "0"}, received_at_ms=1) == []


def test_mark_price_store_update_and_age():
    store = MarkPriceStore()
    prices = parse_mark_price_message(
        [{"s": "ETHUSDT", "p": "10", "i": "10", "r": "0", "T": 5}],
        received_at_ms=5_000,
    )
    assert store.apply(prices) == 1
    assert store.get("ethusdt").mark == 10
    assert store.mark_prices() == {"ETHUSDT": 10.0}
    assert store.age_s(now=8_000) == 3.0
    assert store.snapshot()[0]["symbol"] == "ETHUSDT"
    assert store.age_s() >= 0


@pytest.mark.asyncio
async def test_mark_price_stream_handles_messages_and_reconnects_after_close():
    stop = asyncio.Event()

    async def handler(websocket):
        await websocket.send(
            json.dumps(
                [
                    {"s": "BTCUSDT", "p": "100", "i": "99", "r": "0.0001", "T": 9},
                    {"s": "ETHUSDT", "p": "10", "i": "10", "r": "-0.0002", "T": 9},
                ]
            )
        )
        await websocket.send("not-json")
        await websocket.send(json.dumps([{"s": "NOP", "p": "x"}]))
        await asyncio.sleep(0.1)

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        settings = make_settings(
            binance_ws_base_url=f"ws://127.0.0.1:{port}",
            ws_reconnect_max_sec=1,
        )
        store = MarkPriceStore()
        stream = MarkPriceStream(lambda: settings, store)
        await asyncio.wait_for(stream.run_once(stop), timeout=4)
        assert store.get("BTCUSDT").mark == 100
        assert store.get("ETHUSDT").funding_rate == -0.0002
        assert stream.connected is False
        assert store.last_parse_error == "empty_or_invalid_markprice_message"


@pytest.mark.asyncio
async def test_mark_price_stream_stale_timeout_breaks_connection():
    class FakeWS:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def recv(self):
            raise asyncio.TimeoutError()

    def fake_connect(*args, **kwargs):
        return FakeWS()

    settings = make_settings(ws_stale_sec=5)
    stream = MarkPriceStream(
        lambda: settings, MarkPriceStore(), connect_func=fake_connect
    )
    stop = asyncio.Event()
    ok = await asyncio.wait_for(stream.run_once(stop), timeout=2)
    assert ok is True
    assert stream.last_error == "stale_timeout"
    assert stream.connected is False


def test_parse_funding_info():
    parsed = parse_funding_info(
        [
            {"symbol": "BTCUSDT", "fundingIntervalHours": 8},
            {"symbol": "IDUSDT", "fundingIntervalHours": "1"},
            {"symbol": "BAD", "fundingIntervalHours": 0},
            {"symbol": "X"},
        ]
    )
    assert parsed == {"BTCUSDT": 8, "IDUSDT": 1}


class FakeGateway:
    def __init__(self, payload=None, fail=False):
        self.payload = payload or []
        self.fail = fail
        self.calls = 0

    async def get_funding_info(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("rest down")
        return self.payload


@pytest.mark.asyncio
async def test_funding_info_service_refresh_and_fallback_8h():
    clock = [1_000]
    settings = make_settings()
    gateway = FakeGateway([{"symbol": "IDUSDT", "fundingIntervalHours": 1}])
    service = FundingInfoService(lambda: settings, gateway, clock=lambda: clock[0])
    assert service.interval_hours("IDUSDT") == 8
    assert await service.refresh_if_due() == 1
    assert service.interval_hours("idUSDT") == 1
    assert service.interval_hours("OTHERUSDT") == 8
    # trong 12h không gọi lại
    clock[0] += 60_000
    assert await service.refresh_if_due() == 1
    assert gateway.calls == 1
    # quá 12h → gọi lại; lỗi giữ map cũ
    clock[0] += 12 * 60 * 60 * 1000
    gateway.fail = True
    await service.refresh_if_due()
    assert gateway.calls == 2
    assert service.interval_hours("IDUSDT") == 1
    assert service.last_error == "RuntimeError"
