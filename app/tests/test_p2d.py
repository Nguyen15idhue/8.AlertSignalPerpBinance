from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.ui_ws import LiveBroadcaster
from app.config import ROOT_DIR, Settings
from app.main import create_app
from app.services.indicators import compute_indicators
from app.services.live import build_live_items
from app.services.queries import aggregate_15m, aggregate_5m

ENV_EXAMPLE = ROOT_DIR / ".env.example"
START = 1_800_000_000_000 - (1_800_000_000_000 % 60_000)


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def bar(i: int, *, close: float, low: float, qv: float = 1000.0, tb: float = 500.0, high=None):
    return {
        "open_time": START + i * 60_000,
        "open": close,
        "high": close if high is None else high,
        "low": low,
        "close": close,
        "volume_base": 1.0,
        "quote_volume": qv,
        "trades": 1,
        "taker_buy_base": 1.0,
        "taker_buy_quote": tb,
    }


def row(symbol="BTCUSDT", **kw):
    base = dict(
        symbol=symbol,
        base_asset="BTC",
        status="TRADING",
        market_cap_usd=50_000_000.0,
        qv24_usd=2_000_000.0,
        price_change_24h_pct=1.0,
        last_price=100.0,
        in_universe=True,
        universe_reason="core",
        mcap_source="binance_spot",
        mcap_price_source="spot",
        updated_at=1,
        mcap_stale=False,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_build_live_items_extended_fields_state_warning_long_leg():
    settings = make_settings()
    # pump bars 70
    bars = [bar(i, close=100.0, low=100.0) for i in range(65)]
    for k, idx in enumerate(range(65, 70)):
        close = 102.0 + k * 2
        bars.append(bar(idx, close=close, low=close - 1, high=close + 1, qv=10_000, tb=7_500))
    live = {
        "BTCUSDT": SimpleNamespace(
            mark=110.0, index=109.5, funding_rate=-0.003, basis_pct=-3.5,
            next_funding_time_ms=9, ts_ms=99,
        )
    }
    items = build_live_items(
        [row()],
        live,
        tiers={"BTCUSDT": "HOT"},
        bars_by_symbol={"BTCUSDT": bars},
        recent_signals={"BTCUSDT"},
        armed_open=set(),
        settings=settings,
    )
    it = items[0]
    assert it["price"] == 110.0
    assert it["chg5m"] == pytest.approx(10.0)
    assert it["volRatio5m"] == pytest.approx(10.0)
    assert it["takerBuy5m"] == pytest.approx(0.75)
    assert it["score"] == 80.0
    assert it["legDurationMin"] == 5.0
    assert it["legGainPct"] == pytest.approx(10.0)
    assert "PUMP vừa báo" in it["state"]
    assert "Cảnh báo funding âm/discount" in it["state"]
    assert it["funding_neg"] is True
    assert it["warnings"]
    assert it["mcap"] == 50_000_000.0
    assert it["basis"] == -3.5

    # armed/open override state
    items2 = build_live_items(
        [row()], live, tiers={"BTCUSDT": "COLD"},
        bars_by_symbol={"BTCUSDT": bars}, armed_open={"BTCUSDT"}, settings=settings,
    )
    assert "ARMED/OPEN" in items2[0]["state"]
    # Vừa có signal + đang có trade ARMED/OPEN → vẫn hiển thị dấu hiệu tín hiệu
    items2b = build_live_items(
        [row()], live, tiers={"BTCUSDT": "COLD"},
        bars_by_symbol={"BTCUSDT": bars}, armed_open={"BTCUSDT"},
        recent_signals={"BTCUSDT"}, settings=settings,
    )
    assert "PUMP vừa báo · ARMED/OPEN" in items2b[0]["state"]

    # DÀI (>120') — không alert: grind bars leg > 120, chg5 >= 2%
    grind = []
    for i in range(235):
        low = 100.0 + i * 0.04
        grind.append(bar(i, close=low, low=low))
    for k, idx in enumerate(range(235, 240)):
        close = 112.0 + k
        grind.append(bar(idx, close=close, low=close - 0.5, high=close + 1, qv=10_000, tb=7_500))
    ind = compute_indicators(grind)
    assert ind.leg_duration_min > 120
    it_long = build_live_items(
        [row()], {}, tiers={"BTCUSDT": "COLD"},
        bars_by_symbol={"BTCUSDT": grind}, settings=settings,
    )[0]
    assert it_long["state"].startswith("DÀI (>120')")


def test_aggregate_5m_ohlcv_and_volume():
    bars = []
    for i in range(10):
        bars.append(
            {
                "open_time": START + i * 60_000,
                "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100.5 + i,
                "volume_base": 1.0, "quote_volume": 100.0, "trades": 2,
                "taker_buy_base": 0.5, "taker_buy_quote": 60.0,
            }
        )
    agg = aggregate_5m(bars)
    assert len(agg) == 2
    assert agg[0]["open_time"] == START
    assert agg[0]["open"] == 100
    assert agg[0]["close"] == 104.5
    assert agg[0]["high"] == 105
    assert agg[0]["low"] == 99
    assert agg[0]["quote_volume"] == 500.0
    assert agg[0]["trades"] == 10
    assert agg[0]["taker_buy_quote"] == 300.0
    assert agg[1]["open_time"] == START + 300_000


def test_aggregate_15m_from_1m_bars():
    start15 = (START // 900_000) * 900_000
    bars = []
    for i in range(20):
        bars.append(
            {
                "open_time": start15 + i * 60_000,
                "open": 10 + i, "high": 11 + i, "low": 9 + i, "close": 10.5 + i,
                "volume_base": 1.0, "quote_volume": 100.0, "trades": 2,
                "taker_buy_base": 0.5, "taker_buy_quote": 60.0,
            }
        )
    agg = aggregate_15m(bars)
    assert len(agg) == 2
    assert agg[0]["open_time"] == start15
    assert agg[0]["open"] == 10 and agg[0]["close"] == 10.5 + 14
    assert agg[0]["high"] == 11 + 14 and agg[0]["low"] == 9
    assert agg[0]["quote_volume"] == 1500.0 and agg[0]["trades"] == 30
    assert agg[1]["open_time"] == start15 + 900_000
    assert agg[1]["close"] == 10.5 + 19
    assert agg[1]["quote_volume"] == 500.0


@pytest.mark.asyncio
async def test_broadcaster_drops_old_frames_for_slow_client():
    broadcaster = LiveBroadcaster(max_queue=1)
    q1 = await broadcaster.register()
    q2 = await broadcaster.register()
    assert broadcaster.connection_count == 2
    broadcaster.publish({"type": "snapshot", "n": 1})
    broadcaster.publish({"type": "snapshot", "n": 2})
    broadcaster.publish({"type": "snapshot", "n": 3})
    assert q1.qsize() == 1 and q2.qsize() == 1
    assert (await q1.get())["n"] == 3
    assert (await q2.get())["n"] == 3
    await broadcaster.unregister(q1)
    assert broadcaster.connection_count == 1


class FakeDB:
    async def ping(self):
        return True

    async def count_pending_notifications(self):
        return 0

    async def close(self):
        pass


class FakeConn:
    async def check_all(self):
        return {}

    def health_summary(self):
        return {"status": "ok"}


def _auth():
    token = base64.b64encode(b"admin:change_me_web_password").decode()
    return {"Authorization": f"Basic {token}"}


def test_ws_token_is_short_lived_signed_and_html_has_no_raw_credentials():
    from app.api.ui_ws import make_ws_token, verify_ws_token

    token = make_ws_token("admin", "secret", now_ms_value=1000, ttl_ms=5000)
    assert verify_ws_token(token, "admin", "secret", now_ms_value=2000) is True
    assert verify_ws_token(token, "admin", "wrong", now_ms_value=2000) is False
    assert verify_ws_token(token, "admin", "secret", now_ms_value=6001) is False
    assert verify_ws_token(token + "x", "admin", "secret", now_ms_value=2000) is False
    app = create_app(
        settings=make_settings(),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    with TestClient(app) as client:
        res = client.get("/", headers=_auth())
        assert res.status_code == 200
        raw_b64 = "YWRtaW46Y2hhbmdlX21lX3dlYl9wYXNzd29yZA=="
        assert raw_b64 not in res.text
        assert "wsAuth" in res.text
        # ws_token query hoạt động
        import re

        m = re.search(r'wsAuth:\s*"([^"]+)"', res.text)
        assert m
        ws_token = m.group(1)
        with client.websocket_connect("/ws/live?token=" + ws_token):
            pass
        for path in ("/api/signals", "/api/signals?page_size=201", "/api/signals/999", "/api/klines?symbol=BTCUSDT&interval=1h", "/api/klines?symbol=BTCUSDT", "/api/klines?symbol=BTCUSDT&interval=15m"):
            extra = "" if path != "/api/signals/999" else ""
            r = client.get(path, headers=_auth())
            if "page_size=201" in path or "interval=1h" in path:
                assert r.status_code == 422, path
            elif "/999" in path:
                assert r.status_code == 404, path
            else:
                assert r.status_code == 200, path
        assert "/api/ws-token" not in ""
        # /api/telegram/test khi fake DB không có session -> 503 (POST cần CSRF header)
        assert client.post("/api/telegram/test", headers=_auth()).status_code == 403
        assert client.post(
            "/api/telegram/test",
            headers={**_auth(), "X-Radar-Request": "web"},
        ).status_code == 503
        # WS token endpoint: cần auth + token dùng được cho WS
        assert client.get("/api/ws-token").status_code == 401
        tok_res = client.get("/api/ws-token", headers=_auth())
        assert tok_res.status_code == 200
        ws_token2 = tok_res.json()["token"]
        with client.websocket_connect("/ws/live?token=" + ws_token2):
            pass


def test_ws_live_requires_auth_and_accepts_authenticated():
    app = create_app(
        settings=make_settings(),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/live"):
                pass
        with client.websocket_connect("/ws/live", headers=_auth()):
            pass  # accept rồi đóng sạch
        # query ?auth=base64 cũng được
        raw = base64.b64encode(b"admin:change_me_web_password").decode()
        with client.websocket_connect("/ws/live?auth=" + raw):
            pass
        # page /signals cần auth
        assert client.get("/signals").status_code == 401
        assert client.get("/signals", headers=_auth()).status_code == 200
