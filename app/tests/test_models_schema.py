from __future__ import annotations

import re

from app.config import ROOT_DIR
from app.models import Base

SQL_SCHEMA = ROOT_DIR / "sql" / "001_schema.sql"
SQL_DIR = ROOT_DIR / "sql"
CONSTRAINT_WORDS = {"PRIMARY", "UNIQUE", "KEY", "INDEX", "CONSTRAINT"}


def parse_sql_columns() -> dict[str, set[str]]:
    sql_parts: list[str] = []
    for path in sorted(SQL_DIR.glob("*.sql")):
        sql_parts.append(path.read_text(encoding="utf-8"))
    sql = "\n".join(sql_parts)
    tables: dict[str, set[str]] = {}
    pattern = re.compile(
        r"CREATE TABLE IF NOT EXISTS\s+`?(\w+)`?\s*\((.*?)\)\s*ENGINE=InnoDB",
        re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(sql):
        name = match.group(1)
        body = match.group(2)
        columns: set[str] = set()
        for raw_line in body.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("--"):
                continue
            first = line.split()[0].strip("`")
            if first.upper() in CONSTRAINT_WORDS:
                continue
            columns.add(first)
        tables[name] = columns
    return tables


def test_schema_has_all_expected_tables():
    tables = parse_sql_columns()
    assert set(tables) == {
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
    }
    assert sum(len(cols) for cols in tables.values()) >= 100


def test_models_exactly_match_sql_columns():
    sql_tables = parse_sql_columns()
    model_tables = {
        table.name: {column.name for column in table.columns}
        for table in Base.metadata.tables.values()
    }
    assert set(model_tables) == set(sql_tables)
    for table_name in sorted(model_tables):
        assert model_tables[table_name] == sql_tables[table_name], (
            f"{table_name}: only_model={model_tables[table_name] - sql_tables[table_name]}, "
            f"only_sql={sql_tables[table_name] - model_tables[table_name]}"
        )


def test_schema_key_columns_present():
    tables = parse_sql_columns()
    assert {
        "entry_ref_price",
        "exit_ref_price",
        "funding_events",
        "armed_until",
        "expires_at",
    }.issubset(tables["paper_trades"])
    assert {"dedupe_key", "expires_at", "next_attempt_at", "status"}.issubset(
        tables["notifications"]
    )
    assert {"contract_multiplier", "normalized_base"}.issubset(tables["coin_mapping"])
    assert {"mcap_price_source", "hysteresis_count", "mcap_stale"}.issubset(
        tables["symbols"]
    )
    assert {"leg_start_at", "pump_duration_min", "outcome_status", "alert_status"}.issubset(
        tables["signals"]
    )
    assert "peak_ref_price" not in tables["signals"]
    assert "peak_ref_price" in tables["paper_trades"]
    assert "last_closed_open_time" in tables["collector_state"]
    assert "job" in tables["job_runs"]
