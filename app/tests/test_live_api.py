from __future__ import annotations

import base64
from typing import Any

from fastapi.testclient import TestClient

from app.config import ROOT_DIR, Settings
from app.main import create_app

ENV_EXAMPLE = ROOT_DIR / ".env.example"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


class FakeDatabase:
    async def ping(self) -> bool:
        return True

    async def count_pending_notifications(self) -> int:
        return 0

    async def close(self) -> None:
        pass


class FakeConnectivity:
    async def check_all(self) -> dict[str, Any]:
        return {}

    def health_summary(self) -> dict[str, Any]:
        return {"status": "ok", "binance_rest_ok": True, "binance_ws_ok": True, "telegram_ok": None}


def auth_header():
    token = base64.b64encode(b"admin:change_me_web_password").decode()
    return {"Authorization": f"Basic {token}"}


def make_client():
    app = create_app(
        settings=make_settings(),
        database=FakeDatabase(),
        connectivity=FakeConnectivity(),
        start_background=False,
    )
    return app


def test_symbols_and_live_endpoints_require_auth_and_validate_pagination():
    app = make_client()
    with TestClient(app) as client:
        assert client.get("/api/symbols").status_code == 401
        assert client.get("/api/live").status_code == 401
        headers = auth_header()
        response = client.get("/api/symbols", headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body == {"items": [], "page": 1, "page_size": 50, "total": 0}
        bad = client.get("/api/symbols?page_size=201", headers=headers)
        assert bad.status_code == 422
        live = client.get("/api/live", headers=headers)
        assert live.status_code == 200
        live_body = live.json()
        assert live_body["items"] == []
        assert live_body["count"] == 0
        assert live_body["ws_connected"] is False
