"""Database engine/session helpers (P0).

- Async SQLAlchemy 2 + aiomysql.
- Không tự create_all: schema do `sql/001_schema.sql` quản lý.
- Cung cấp ping/retry khởi động, đếm notification PENDING, nạp app_settings.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings
from app.models import AppSetting, Notification

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, settings: Settings) -> None:
        self.url = settings.sqlalchemy_database_url
        self.engine: AsyncEngine = create_async_engine(
            self.url,
            pool_pre_ping=True,
            pool_recycle=1800,
            pool_size=10,
            max_overflow=10,
            echo=False,
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False
        )

    async def ping(self) -> bool:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True

    async def wait_ready(
        self, attempts: int = 12, base_delay: float = 1.0, max_delay: float = 5.0
    ) -> None:
        """Chờ MySQL sẵn sàng với backoff nhỏ trước khi bật background tasks."""
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                await self.ping()
                logger.info(
                    "Database connection ready",
                    extra={"job": "db", "context": {"attempt": attempt}},
                )
                return
            except Exception as exc:  # pragma: no cover - phụ thuộc môi trường
                last_error = exc
                delay = min(base_delay * attempt, max_delay)
                logger.warning(
                    "Database not ready; retrying",
                    extra={
                        "job": "db",
                        "context": {
                            "attempt": attempt,
                            "attempts": attempts,
                            "delay_s": delay if attempt < attempts else 0,
                            "error": type(exc).__name__,
                        },
                    },
                )
                if attempt < attempts:
                    await asyncio.sleep(delay)
        raise RuntimeError("Database not ready after retries") from last_error

    async def count_pending_notifications(self) -> int:
        async with self.session_factory() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.status == "PENDING")
            )
            return int(value or 0)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as session:
            yield session

    async def close(self) -> None:
        await self.engine.dispose()


async def load_settings_overrides(
    session_factory: async_sessionmaker[AsyncSession],
) -> Mapping[str, Any]:
    """Đọc toàn bộ bảng app_settings -> {ENV_KEY: JSON value}."""
    async with session_factory() as session:
        rows = (await session.execute(select(AppSetting))).scalars().all()
        return {row.k: row.v for row in rows}
