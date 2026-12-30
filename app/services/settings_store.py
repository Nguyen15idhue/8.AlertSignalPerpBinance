"""API cấu hình /settings (P3-C): metadata validate range + lưu app_settings."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import (
    IMMUTABLE_ENV_KEYS,
    OVERRIDABLE_ENV_KEYS,
    Settings,
    SettingsManager,
    _ENV_KEY_TO_FIELD,
)
from app.models import AppSetting

logger = logging.getLogger(__name__)

SECRET_FIELDS = {
    "mysql_password",
    "mysql_root_password",
    "database_url",
    "web_password",
    "binance_api_key",
    "binance_api_secret",
    "telegram_bot_token",
    "ai_api_key",
    "coinpaprika_api_key",
    "coingecko_api_key",
    "dexscreener_api_key",
}
IMMUTABLE_DISPLAY_KEYS = (
    "OUTCOME_HORIZON_MIN",
    "PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN",
    "ENABLE_PRIVATE_ACCOUNT",
    "PRIVATE_API_POLL_SEC",
    "WEB_USERNAME",
)


class InvalidSettingsError(ValueError):
    def __init__(self, message: str, *, errors: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.errors = errors or []


def _type_name(annotation: Any) -> str:
    if annotation is bool:
        return "bool"
    if annotation is int:
        return "int"
    if annotation is float:
        return "float"
    if annotation is str:
        return "str"
    return "str"


def _constraints(field_info: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in getattr(field_info, "metadata", []) or []:
        for attr in (
            "ge",
            "le",
            "gt",
            "lt",
            "min_length",
            "max_length",
            "pattern",
        ):
            if hasattr(item, attr):
                value = getattr(item, attr)
                if value is not None:
                    out[attr] = value
    return out


def editable_metadata(settings: Settings) -> dict[str, dict[str, Any]]:
    data: dict[str, dict[str, Any]] = {}
    current = settings.model_dump()
    for name, field in Settings.model_fields.items():
        env_key = (field.alias or name).upper()
        if env_key not in OVERRIDABLE_ENV_KEYS:
            continue
        data[env_key] = {
            "env_key": env_key,
            "field": name,
            "type": _type_name(field.annotation),
            "value": current.get(name),
            "constraints": _constraints(field),
        }
    return data


def immutable_display(settings: Settings) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for env_key in IMMUTABLE_DISPLAY_KEYS:
        field_name = _ENV_KEY_TO_FIELD.get(env_key)
        if field_name is None:
            continue
        value: Any = getattr(settings, field_name)
        if field_name in SECRET_FIELDS:
            value = "***"
        out.append(
            {
                "env_key": env_key,
                "field": field_name,
                "value": value,
                "editable": False,
            }
        )
    return out


class SettingsRepository(Protocol):
    async def load_overrides(self) -> dict[str, Any]: ...

    async def save_overrides(
        self, updates: Mapping[str, Any], *, updated_at: int
    ) -> None: ...

    async def get_updated_at(self) -> dict[str, int]: ...


class SqlSettingsRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def load_overrides(self) -> dict[str, Any]:
        async with self._session_factory() as session:
            rows = (await session.execute(select(AppSetting))).scalars().all()
            return {str(r.k).upper(): r.v for r in rows}

    async def save_overrides(
        self, updates: Mapping[str, Any], *, updated_at: int
    ) -> None:
        async with self._session_factory() as session:
            for raw_key, value in updates.items():
                key = str(raw_key).upper()
                row = await session.get(AppSetting, key)
                if row is None:
                    session.add(
                        AppSetting(k=key, v=value, updated_at=updated_at)
                    )
                else:
                    row.v = value
                    row.updated_at = updated_at
            await session.commit()

    async def get_updated_at(self) -> dict[str, int]:
        async with self._session_factory() as session:
            rows = (await session.execute(select(AppSetting))).scalars().all()
            return {str(r.k).upper(): int(r.updated_at) for r in rows}


async def get_settings_payload(
    manager: SettingsManager,
    repository: SettingsRepository | None,
) -> dict[str, Any]:
    current = manager.current
    editable = editable_metadata(current)
    updated_at: dict[str, int] = {}
    if repository is not None:
        try:
            updated_at = await repository.get_updated_at()
        except Exception:
            logger.exception(
                "Load app_settings updated_at failed", extra={"job": "settings"}
            )
    field_to_env = {
        name: (field.alias or name).upper()
        for name, field in Settings.model_fields.items()
    }
    overrides = sorted(
        field_to_env.get(name, name.upper())
        for name in manager.active_override_keys
    )
    return {
        "editable": editable,
        "values": {key: meta["value"] for key, meta in editable.items()},
        "immutable": immutable_display(current),
        "overrides": overrides,
        "updated_at": updated_at,
    }


def validate_settings_update(
    manager: SettingsManager,
    existing_overrides: Mapping[str, Any],
    updates: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(updates, Mapping) or not updates:
        raise InvalidSettingsError("Body phải là JSON object {ENV_KEY: value} không rỗng")
    normalized = {str(k).strip().upper(): v for k, v in updates.items()}
    unknown = sorted(k for k in normalized if k not in _ENV_KEY_TO_FIELD)
    if unknown:
        raise InvalidSettingsError(
            f"Khóa không tồn tại: {', '.join(unknown)}",
            errors=[{"key": k, "msg": "unknown key"} for k in unknown],
        )
    immutable = sorted(k for k in normalized if k in IMMUTABLE_ENV_KEYS)
    if immutable:
        raise InvalidSettingsError(
            f"Khóa không cho phép sửa: {', '.join(immutable)}",
            errors=[{"key": k, "msg": "immutable"} for k in immutable],
        )
    merged_overrides: dict[str, Any] = {}
    for key, value in existing_overrides.items():
        k = str(key).upper()
        if k in _ENV_KEY_TO_FIELD and k not in IMMUTABLE_ENV_KEYS:
            merged_overrides[k] = value
    merged_overrides.update(normalized)
    merged = manager.base.model_dump()
    for env_key, value in merged_overrides.items():
        field = _ENV_KEY_TO_FIELD.get(env_key)
        if field is not None and env_key not in IMMUTABLE_ENV_KEYS:
            merged[field] = value
    try:
        validated = Settings.model_validate(merged)
    except ValidationError as exc:
        errors = [
            {"key": ".".join(str(p) for p in err.get("loc", [])), "msg": err.get("msg", "")}
            for err in exc.errors(include_url=False)
        ]
        raise InvalidSettingsError("Giá trị không hợp lệ", errors=errors) from exc
    # Trả validated settings (không dùng trực tiếp) và overrides đã chuẩn hóa
    _ = validated
    return normalized, merged_overrides


async def update_settings(
    manager: SettingsManager,
    repository: SettingsRepository,
    updates: Mapping[str, Any],
    *,
    now_ms_value: int,
) -> dict[str, Any]:
    existing = await repository.load_overrides()
    normalized, merged_overrides = validate_settings_update(
        manager, existing, updates
    )
    await repository.save_overrides(normalized, updated_at=now_ms_value)
    changed = manager.apply_overrides(merged_overrides)
    logger.info(
        "Settings updated via API",
        extra={
            "job": "settings",
            "context": {"keys": sorted(normalized), "changed": changed},
        },
    )
    current = manager.current
    values = {
        key: getattr(current, _ENV_KEY_TO_FIELD[key])
        for key in normalized
        if key in _ENV_KEY_TO_FIELD
    }
    return {
        "updated_keys": sorted(normalized),
        "changed": changed,
        "values": values,
        "updated_at": now_ms_value,
    }
