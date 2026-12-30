from __future__ import annotations

import base64
from typing import Any

from fastapi.testclient import TestClient

from app.config import ROOT_DIR, Settings
from app.main import create_app, credentials_valid

ENV_EXAMPLE = ROOT_DIR / ".env.example"
USERNAME = "admin"
PASSWORD = "change_me_web_password"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def auth_header(username: str = USERNAME, password: str = PASSWORD) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class FakeDatabase:
    def __init__(self, ok: bool = True, pending: int = 3):
        self.ok = ok
        self.pending = pending
        self.closed = False
        self.ping_calls = 0

    async def ping(self) -> bool:
        self.ping_calls += 1
        return self.ok

    async def count_pending_notifications(self) -> int:
        if not self.ok:
            raise RuntimeError("db down")
        return self.pending

    async def close(self) -> None:
        self.closed = True


class FakeConnectivity:
    def __init__(self):
        self.check_calls = 0

    async def check_all(self) -> dict[str, Any]:
        self.check_calls += 1
        return {
            "checked_at": 1700000000000,
            "binance_rest": {"ok": True, "latency_ms": 1.0, "detail": "ok"},
            "binance_ws": {"ok": True, "latency_ms": 2.0, "detail": "ok"},
            "telegram": {"ok": None, "configured": False, "detail": "not configured"},
        }

    def health_summary(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "checked_at": 1700000000000,
            "age_s": 12.3,
            "binance_rest_ok": True,
            "binance_ws_ok": True,
            "telegram_ok": None,
        }


def make_client(*, db_ok: bool = True):
    fake_db = FakeDatabase(ok=db_ok, pending=3)
    fake_conn = FakeConnectivity()
    app = create_app(
        settings=make_settings(),
        database=fake_db,
        connectivity=fake_conn,
        start_background=False,
    )
    return app, fake_db, fake_conn


def test_credentials_valid_handles_malformed_and_colon_password():
    assert credentials_valid(None, "u", "p") is False
    assert credentials_valid("", "u", "p") is False
    assert credentials_valid("Bearer abc", "u", "p") is False
    assert credentials_valid("Basic !!!notbase64", "u", "p") is False
    assert credentials_valid("Basic " + base64.b64encode(b"nocolon").decode(), "u", "p") is False
    header = "Basic " + base64.b64encode(b"user:pa:ss:word").decode()
    assert credentials_valid(header, "user", "pa:ss:word") is True
    assert credentials_valid(header, "user", "wrong") is False
    assert credentials_valid(header, "other", "pa:ss:word") is False


def test_healthz_is_public_and_reports_db_and_connectivity_summary():
    app, fake_db, _ = make_client()
    with TestClient(app) as client:
        response = client.get("/api/healthz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["db"] == {"ok": True, "pending_notifications": 3}
        assert body["notify_pending"] == 3
        assert body["connectivity"]["status"] == "ok"
        assert body["ws_age_s"] is None
        assert body["poller"] == "not_started"
        assert body["jobs"] == []
    assert fake_db.closed is True


def test_healthz_returns_503_when_db_down():
    app, _, _ = make_client(db_ok=False)
    with TestClient(app) as client:
        response = client.get("/api/healthz")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert body["db"]["ok"] is False
        assert body["db"]["error"] == "DatabasePingFailed"


def test_healthz_returns_503_when_ws_stale():
    class StaleLiveStore:
        last_msg_at_ms = 1000
        connected = False

        def age_s(self, now=None):
            return 9999.0

    app, _, _ = make_client()
    app.state.live_store = StaleLiveStore()
    with TestClient(app) as client:
        response = client.get("/api/healthz")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert body["ws_ok"] is False


def test_protected_routes_require_basic_auth():
    app, _, fake_conn = make_client()
    with TestClient(app) as client:
        for path in ("/", "/metrics", "/api/connectivity"):
            response = client.get(path)
            assert response.status_code == 401, path
            assert "Basic" in response.headers.get("www-authenticate", "")

        bad = client.get("/", headers=auth_header(password="wrong"))
        assert bad.status_code == 401
        malformed = client.get("/", headers={"Authorization": "Basic not-b64"})
        assert malformed.status_code == 401
        wrong_user = client.get("/", headers=auth_header(username="nobody"))
        assert wrong_user.status_code == 401
        assert fake_conn.check_calls == 0

        ok = client.get("/", headers=auth_header())
        assert ok.status_code == 200
        assert "Pump-Short Radar" in ok.text


def test_connectivity_endpoint_requires_auth_and_runs_fresh_check():
    app, _, fake_conn = make_client()
    with TestClient(app) as client:
        assert client.get("/api/connectivity").status_code == 401
        response = client.get("/api/connectivity", headers=auth_header())
        assert response.status_code == 200
        body = response.json()
        assert body["binance_rest"]["ok"] is True
        assert body["telegram"]["configured"] is False
    assert fake_conn.check_calls == 1


def test_metrics_requires_auth_and_contains_key_gauges():
    app, _, _ = make_client()
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 401
        response = client.get("/metrics", headers=auth_header())
        assert response.status_code == 200
        assert "text/plain" in response.headers["content-type"]
        text = response.text
        assert "pumpshort_up 1" in text
        assert "pumpshort_db_up 1" in text
        assert "pumpshort_notify_pending 3" in text
        assert "pumpshort_connectivity_binance_rest_ok 1" in text
        assert "pumpshort_connectivity_telegram_ok -1" in text
