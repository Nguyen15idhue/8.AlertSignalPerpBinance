from __future__ import annotations

import json
import logging

from app.logging_config import JsonFormatter, redact


def _make_record(msg="hello %s", args=("world",), level=logging.INFO):
    record = logging.LogRecord(
        name="app.test",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )
    return record


def test_json_formatter_fields_and_redaction():
    record = _make_record()
    record.job = "ws_markprice"
    record.context = {
        "symbol": "BTCUSDT",
        "password": "super-secret",
        "nested": {"telegram_token": "123:ABC", "api_key": "xyz", "ok": True},
        "list": [{"authorization": "Basic abc"}, {"safe": "value"}],
    }
    payload = json.loads(JsonFormatter().format(record))
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert payload["job"] == "ws_markprice"
    assert payload["msg"] == "hello world"
    assert payload["context"]["symbol"] == "BTCUSDT"
    assert payload["context"]["password"] == "***"
    assert payload["context"]["nested"]["telegram_token"] == "***"
    assert payload["context"]["nested"]["api_key"] == "***"
    assert payload["context"]["nested"]["ok"] is True
    assert payload["context"]["list"][0]["authorization"] == "***"
    assert payload["context"]["list"][1]["safe"] == "value"
    serialized = json.dumps(payload, ensure_ascii=False)
    for secret in ("super-secret", "123:ABC", "xyz", "Basic abc"):
        assert secret not in serialized


def test_redact_non_dict_values():
    assert redact("plain") == "plain"
    assert redact([1, {"secret": "x"}]) == [1, {"secret": "***"}]


def test_json_formatter_always_has_stable_fields_and_redacts_mapping_args():
    record = _make_record("payload=%(token)s", args=({"token": "super-secret"},))
    payload = json.loads(JsonFormatter().format(record))
    assert payload["context"] == {}
    assert payload["exc"] is None
    assert "super-secret" not in json.dumps(payload)
    assert "***" in payload["msg"]


def test_redact_telegram_token_in_url_and_message():
    token = "123456789:ABCDEF_SECRET_TOKEN_123"
    record = _make_record(
        f"HTTP Request: GET https://api.telegram.org/bot{token}/getMe", args=()
    )
    payload = json.loads(JsonFormatter().format(record))
    assert "ABCDEF_SECRET_TOKEN_123" not in json.dumps(payload)
    assert "/bot***" in payload["msg"]
    assert token not in json.dumps(redact(f"x {token} y"))


def test_exception_is_included():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord(
            name="app.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="failed",
            args=(),
            exc_info=__import__("sys").exc_info(),
        )
    payload = json.loads(JsonFormatter().format(record))
    assert "ValueError: boom" in payload["exc"]
