"""Cấu hình logging JSON ra stdout cho toàn bộ app (P0)."""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "signature",
    "cookie",
)

# Telegram Bot API đặt token trong path: /bot<id>:<secret>/getMe
_TELEGRAM_BOT_PATH_RE = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")
# Phòng hờ token xuất hiện dạng query/string thường.
_TELEGRAM_TOKEN_VALUE_RE = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b")


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def redact_text(text: str) -> str:
    text = _TELEGRAM_BOT_PATH_RE.sub("/bot***", text)
    text = _TELEGRAM_TOKEN_VALUE_RE.sub("***", text)
    # Che token/auth trong query string (?token=..., ?auth=...) nếu lọt vào log.
    text = re.sub(r"(?i)([?&](?:auth|token)=)[^&\s\"']+", r"\1***", text)
    return text


def redact(value: Any) -> Any:
    """Che đệ quy các field nhạy cảm trong context log."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _is_sensitive_key(key_str):
                redacted[key_str] = "***"
            else:
                redacted[key_str] = redact(item)
        return redacted
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
    """Format log thành 1 dòng JSON với các trường cố định."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=timezone.utc)
        # mapping-style args có thể chứa dict secret: che trước khi %-format.
        args = redact(record.args) if isinstance(record.args, dict) else record.args
        if args is record.args:
            message = record.getMessage()
        else:
            try:
                message = str(record.msg) % args
            except (TypeError, ValueError, KeyError):
                message = record.getMessage()
        payload: dict[str, Any] = {
            "ts": timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "job": getattr(record, "job", "app"),
            "msg": redact(message),
            "context": redact(getattr(record, "context", None) or {}),
            "exc": redact(self.formatException(record.exc_info)) if record.exc_info else None,
        }
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Cấu hình root logger + uvicorn loggers dùng chung JSON formatter."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
        uv_logger.setLevel(level.upper())

    # httpx log full request URL ở mức INFO -> URL Telegram chứa bot token.
    # Không bao giờ bật INFO cho các logger này; lỗi đã được service tự bắt/redact.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
