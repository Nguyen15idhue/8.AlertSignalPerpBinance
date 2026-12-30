from __future__ import annotations

import os

import pytest
from sqlalchemy import delete, text

from app.config import ROOT_DIR, Settings, SettingsManager
from app.db import Database, load_settings_overrides
from app.models import AppSetting, Notification

ENV_EXAMPLE = ROOT_DIR / ".env.example"
TEST_DB_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL, reason="TEST_DATABASE_URL chưa được đặt (cần MySQL test)"
)


@pytest.mark.asyncio
async def test_mysql_schema_models_overrides_and_pending_count():
    settings = Settings(_env_file=str(ENV_EXAMPLE), database_url=TEST_DB_URL)
    db = Database(settings)
    try:
        assert await db.ping() is True
        async with db.session() as session:
            tables = set(
                (await session.execute(text("SHOW TABLES"))).scalars().all()
            )
            assert {
                "symbols",
                "klines_1m",
                "signals",
                "paper_trades",
                "notifications",
                "app_settings",
                "collector_state",
                "coin_mapping",
                "token_info_cache",
                "job_runs",
                "my_trades",
                "api_state",
                "signal_near_misses",
                "paper_skips",
                "funding_quotes",
                "external_asset_map",
                "external_snapshot",
                "signal_analysis",
                "ai_chat_sessions",
                "ai_chat_messages",
                "ai_chat_tool_calls",
            }.issubset(tables)

            test_keys = ("SIG_CHG_5M_MIN_PCT", "OUTCOME_HORIZON_MIN")
            await session.execute(
                delete(AppSetting).where(AppSetting.k.in_(test_keys))
            )
            await session.execute(
                delete(Notification).where(Notification.dedupe_key.like("TEST:%"))
            )
            session.add(
                AppSetting(k="SIG_CHG_5M_MIN_PCT", v=4.25, updated_at=1)
            )
            session.add(
                AppSetting(k="OUTCOME_HORIZON_MIN", v=60, updated_at=1)
            )
            await session.commit()

        manager = SettingsManager(settings)
        manager.set_override_loader(
            lambda: load_settings_overrides(db.session_factory)
        )
        assert await manager.reload() is True
        assert manager.current.sig_chg_5m_min_pct == 4.25
        assert manager.current.outcome_horizon_min == 120  # immutable

        # clean app_settings and check reload returns base
        async with db.session() as session:
            await session.execute(
                delete(AppSetting).where(
                    AppSetting.k.in_(("SIG_CHG_5M_MIN_PCT", "OUTCOME_HORIZON_MIN"))
                )
            )
            await session.commit()
        assert await manager.reload() is True
        assert manager.current.sig_chg_5m_min_pct == 4.0

        baseline = await db.count_pending_notifications()
        async with db.session() as session:
            session.add(
                Notification(
                    dedupe_key="TEST:integration:1",
                    kind="TEST",
                    signal_id=None,
                    chat_id="1",
                    text="hello",
                    status="PENDING",
                    attempts=0,
                    created_at=1,
                )
            )
            await session.commit()
        assert await db.count_pending_notifications() == baseline + 1

        async with db.session() as session:
            await session.execute(
                delete(Notification).where(
                    Notification.dedupe_key == "TEST:integration:1"
                )
            )
            await session.commit()
        assert await db.count_pending_notifications() == baseline
    finally:
        await db.close()
