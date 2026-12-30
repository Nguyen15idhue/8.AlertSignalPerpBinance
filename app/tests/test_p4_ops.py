from __future__ import annotations

import base64
import subprocess
import sys
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT_DIR, Settings
from app.main import create_app
from app.services.housekeeping import (
    DAY_MS,
    HOUR_MS,
    HealthSnapshot,
    HousekeepingService,
    SystemHealthMonitor,
    evaluate_system_alerts,
    format_system_alert_text,
    retention_cutoffs,
)

ENV_EXAMPLE = ROOT_DIR / ".env.example"
USER = "admin"
PW = "change_me_web_password"


def make_settings(**overrides):
    base = {
        "telegram_chat_id": "",
        "tg_notify_system": False,
    }
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


def auth(username=USER, password=PW):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class FakeHKRepo:
    def __init__(self):
        self.klines_deleted = 0
        self.nm_deleted = 0
        self.klines_cutoff = None
        self.nm_cutoff = None
        self.jobs: dict[str, dict[str, Any]] = {}
        self.stuck = (0, None)
        self.bapi_last_ok = None
        self.notifications: dict[str, dict[str, Any]] = {}

    async def delete_klines_before(self, cutoff_ms: int) -> int:
        self.klines_cutoff = cutoff_ms
        return self.klines_deleted

    async def delete_near_misses_before(self, cutoff_ms: int) -> int:
        self.nm_cutoff = cutoff_ms
        return self.nm_deleted

    async def delete_external_before(self, cutoff_ms: int) -> int:
        return 0

    async def record_job(self, job, *, ok, error=None, meta=None, now_ms_value):
        self.jobs[job] = {"ok": ok, "error": error, "meta": dict(meta or {}), "at": now_ms_value}

    async def list_job_runs(self):
        return []

    async def count_stuck_notifications(self, now_ms_value, older_than_ms):
        return self.stuck

    async def get_bapi_last_ok_at(self):
        return self.bapi_last_ok

    async def enqueue_system_notification(self, *, dedupe_key, chat_id, text, expires_at, created_at):
        if dedupe_key in self.notifications:
            return False
        self.notifications[dedupe_key] = {
            "chat_id": chat_id,
            "text": text,
            "expires_at": expires_at,
            "created_at": created_at,
        }
        return True


def test_retention_cutoffs_and_housekeeping_run_once():
    settings = make_settings()
    now = 100 * DAY_MS
    k_cut, nm_cut = retention_cutoffs(now, settings)
    assert k_cut == now - 60 * DAY_MS
    assert nm_cut == now - 30 * DAY_MS
    repo = FakeHKRepo()
    repo.klines_deleted = 12
    repo.nm_deleted = 3
    service = HousekeepingService(lambda: settings, repo)
    meta = asyncio_run(service.run_once(now_ms_value=now))
    assert meta["deleted_klines"] == 12
    assert meta["deleted_near_misses"] == 3
    assert repo.klines_cutoff == k_cut and repo.nm_cutoff == nm_cut
    job = repo.jobs["housekeeping"]
    assert job["ok"] is True and job["at"] == now
    assert job["meta"]["deleted_klines"] == 12


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


def test_evaluate_system_alerts_all_and_healthy():
    settings = make_settings()
    now = 10 * DAY_MS
    healthy = HealthSnapshot(
        now_ms=now,
        ws_age_s=1.0,
        live_store_present=True,
        blocked_until_ms=0,
        blocked_reason=None,
        api_state_error=None,
        stuck_pending_count=0,
        oldest_stuck_created_at=None,
        bapi_last_ok_at=now - 1000,
    )
    assert evaluate_system_alerts(healthy, settings) == []

    alerts = evaluate_system_alerts(
        HealthSnapshot(
            now_ms=now,
            ws_age_s=360.0,
            live_store_present=True,
            blocked_until_ms=now + 60_000,
            blocked_reason="418",
            api_state_error="DBDown",
            stuck_pending_count=2,
            oldest_stuck_created_at=now - 600_000,
            bapi_last_ok_at=now - 25 * HOUR_MS,
        ),
        settings,
    )
    keys = {a.key for a in alerts}
    assert keys == {
        "WS_STALE",
        "REST_BLOCKED",
        "API_STATE_ERROR",
        "NOTIFY_STUCK",
        "BAPI_CACHE_STALE",
    }
    text = format_system_alert_text(alerts[0], now_ms_value=now)
    assert "CẢNH BÁO HỆ THỐNG" in text and "<b>" in text


def test_monitor_logs_and_enqueues_system_alert_dedupe():
    settings = make_settings(
        telegram_chat_id="-100123",
        tg_notify_system=True,
        health_alert_interval_min=10,
    )
    now = 20 * DAY_MS
    repo = FakeHKRepo()
    repo.bapi_last_ok = now - 30 * HOUR_MS
    monitor = SystemHealthMonitor(
        lambda: settings,
        repo,  # type: ignore[arg-type]
        live_store=None,
        api_state_store=None,
        clock=lambda: now,
    )

    async def scenario():
        first = await monitor.run_once(now_ms_value=now)
        second = await monitor.run_once(now_ms_value=now + 1000)
        return first, second

    first, second = asyncio_run(scenario())
    assert first == ["BAPI_CACHE_STALE"]
    assert second == ["BAPI_CACHE_STALE"]
    # Dedupe theo bucket 10' → chỉ 1 notification SYSTEM
    assert len(repo.notifications) == 1
    row = next(iter(repo.notifications.values()))
    assert row["chat_id"] == "-100123"
    assert "BẢO HỆ THỐNG" in row["text"] or "CẢNH BÁO HỆ THỐNG" in row["text"]
    assert row["expires_at"] == now + 600_000
    # Tắt Telegram system → chỉ log, không enqueue
    off = make_settings(telegram_chat_id="-100123", tg_notify_system=False)
    repo2 = FakeHKRepo()
    repo2.bapi_last_ok = now - 30 * HOUR_MS
    mon2 = SystemHealthMonitor(lambda: off, repo2, clock=lambda: now)  # type: ignore[arg-type]
    assert asyncio_run(mon2.run_once(now_ms_value=now)) == ["BAPI_CACHE_STALE"]
    assert repo2.notifications == {}


def test_new_ops_config_defaults_and_env_sync():
    settings = make_settings()
    assert settings.klines_retention_days == 60
    assert settings.near_miss_retention_days == 30
    assert settings.external_context_retention_days == 90
    assert settings.housekeeping_interval_min == 60
    assert settings.health_alert_interval_min == 10
    assert settings.ws_alert_stale_sec == 300
    assert settings.notify_stuck_alert_sec == 300
    assert settings.bapi_cache_alert_hours == 24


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


class DoneTask:
    def __init__(self, name="outcome_evaluator"):
        self._name = name

    def get_name(self):
        return self._name

    def done(self):
        return True

    def cancelled(self):
        return False


def test_all_protected_routes_require_auth_except_healthz():
    app = create_app(
        settings=make_settings(),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    protected = [
        "/", "/signals", "/paper", "/stats", "/settings", "/account", "/chat",
        "/metrics", "/api/connectivity", "/api/live", "/api/symbols",
        "/api/signals", "/api/signals/1", "/api/paper", "/api/paper/summary",
        "/api/stats/breakdown?dim=hour", "/api/stats/near-misses",
        "/api/settings", "/api/ws-token", "/api/account/summary",
        "/api/account/trades", "/api/klines?symbol=BTCUSDT",
        "/api/signals/1/context", "/api/chat/sessions",
    ]
    with TestClient(app) as client:
        for path in protected:
            assert client.get(path).status_code == 401, path
        assert client.get("/api/healthz").status_code == 200
        # POST/PUT cần CSRF header thậm chí sau khi đã auth
        assert client.put("/api/settings", headers=auth(), json={}).status_code == 403
        assert client.post(
            "/api/outcomes/recompute-labels",
            headers={**auth(), "X-Radar-Request": "web"},
        ).status_code == 503


def test_healthz_reports_jobs_and_red_when_background_task_failed():
    app = create_app(
        settings=make_settings(),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    with TestClient(app) as client:
        app.state.tasks = [DoneTask("paper_engine")]
        res = client.get("/api/healthz")
        assert res.status_code == 503
        body = res.json()
        assert body["status"] == "degraded"
        assert body["jobs"] == [{"job": "paper_engine", "state": "failed"}]


def test_scan_cli_dry_run_help_no_network():
    proc = subprocess.run(
        [sys.executable, "-m", "app.tools.scan", "--symbols", "BTCUSDT,ETHUSDT", "--limit", "241", "--dry-run"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        cwd=str(ROOT_DIR),
    )
    assert proc.returncode == 0, proc.stderr
    assert "Kế hoạch scan" in proc.stdout
    assert '"total_weight": 4' in proc.stdout
    proc2 = subprocess.run(
        [sys.executable, "-m", "app.tools.scan", "--symbols", "BTCUSDT", "--limit", "0"],
        capture_output=True, text=True, timeout=30, cwd=str(ROOT_DIR),
    )
    assert proc2.returncode == 2
