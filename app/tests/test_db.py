from __future__ import annotations

import asyncio

import pytest

from app.config import ROOT_DIR, Settings
from app.db import Database

ENV_EXAMPLE = ROOT_DIR / ".env.example"


@pytest.mark.asyncio
async def test_wait_ready_retries_without_sleeping_after_last_attempt(monkeypatch):
    settings = Settings(_env_file=str(ENV_EXAMPLE))
    db = Database(settings)

    attempts = 0
    sleeps: list[float] = []

    async def failing_ping() -> bool:
        nonlocal attempts
        attempts += 1
        raise ConnectionError("db down")

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(db, "ping", failing_ping)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    with pytest.raises(RuntimeError, match="Database not ready"):
        await db.wait_ready(attempts=3, base_delay=1.0, max_delay=5.0)

    assert attempts == 3
    assert sleeps == [1.0, 2.0]
    await db.close()


@pytest.mark.asyncio
async def test_wait_ready_returns_on_first_success(monkeypatch):
    settings = Settings(_env_file=str(ENV_EXAMPLE))
    db = Database(settings)

    async def ok_ping() -> bool:
        return True

    monkeypatch.setattr(db, "ping", ok_ping)
    await db.wait_ready(attempts=3)
    await db.close()
