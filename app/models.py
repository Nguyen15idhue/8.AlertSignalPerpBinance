"""SQLAlchemy 2 models — khớp sql/001_schema.sql (P0).

Lưu ý: schema được khởi tạo bởi MySQL init script; models không tự create_all
để tránh lệch DDL. Mọi timestamp là epoch milliseconds UTC (BIGINT).
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Double,
    Enum as SAEnum,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Symbol(Base):
    __tablename__ = "symbols"

    symbol: Mapped[str] = mapped_column(String(24), primary_key=True)
    base_asset: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="TRADING")
    price_precision: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    qty_precision: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    onboard_date: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    token_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    token_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    chain_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contract_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    market_cap_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    circulating_supply: Mapped[float | None] = mapped_column(Double, nullable=True)
    manual_mcap_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    mcap_source: Mapped[str | None] = mapped_column(String(24), nullable=True)
    mcap_price_source: Mapped[str | None] = mapped_column(String(24), nullable=True)
    mcap_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    mcap_updated_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    qv24_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    price_change_24h_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    last_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    in_universe: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    universe_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    hysteresis_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0
    )
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class Kline1m(Base):
    __tablename__ = "klines_1m"

    symbol: Mapped[str] = mapped_column(String(24), primary_key=True)
    open_time: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    open: Mapped[float] = mapped_column(Double, nullable=False)
    high: Mapped[float] = mapped_column(Double, nullable=False)
    low: Mapped[float] = mapped_column(Double, nullable=False)
    close: Mapped[float] = mapped_column(Double, nullable=False)
    volume_base: Mapped[float] = mapped_column(Double, nullable=False)
    quote_volume: Mapped[float] = mapped_column(Double, nullable=False)
    trades: Mapped[int] = mapped_column(Integer, nullable=False)
    taker_buy_base: Mapped[float] = mapped_column(Double, nullable=False)
    taker_buy_quote: Mapped[float] = mapped_column(Double, nullable=False)


class Signal(Base):
    __tablename__ = "signals"
    __table_args__ = (UniqueConstraint("symbol", "trigger_time", name="uq_sym_trigger"),)

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    symbol: Mapped[str] = mapped_column(String(24), nullable=False)
    trigger_time: Mapped[int] = mapped_column(BigInteger, nullable=False)
    detected_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trigger_price: Mapped[float] = mapped_column(Double, nullable=False)
    leg_start_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    leg_duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_low: Mapped[float | None] = mapped_column(Double, nullable=True)
    leg_gain_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    chg_1m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    chg_5m_pct: Mapped[float] = mapped_column(Double, nullable=False)
    chg_15m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    chg_1h_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    qv_5m: Mapped[float] = mapped_column(Double, nullable=False)
    vol_ratio_5m: Mapped[float] = mapped_column(Double, nullable=False)
    taker_buy_1m: Mapped[float | None] = mapped_column(Double, nullable=True)
    taker_buy_5m: Mapped[float] = mapped_column(Double, nullable=False)
    score: Mapped[float] = mapped_column(Double, nullable=False)
    market_cap_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    qv24_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    funding_rate: Mapped[float | None] = mapped_column(Double, nullable=True)
    basis_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    flags: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    alert_status: Mapped[str] = mapped_column(
        SAEnum(
            "NONE",
            "QUEUED",
            "SENT",
            "SUPPRESSED_CAP",
            "SUPPRESSED_STALE",
            "FAILED",
            name="signal_alert_status",
        ),
        nullable=False,
        default="NONE",
    )
    outcome_status: Mapped[str] = mapped_column(
        SAEnum("PENDING", "DONE", "INCOMPLETE", name="outcome_status"),
        nullable=False,
        default="PENDING",
    )
    peak_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    peak_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    peak_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    trough_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    trough_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    max_dd_from_peak_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    trough_vs_trigger_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    time_to_peak_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_to_trough_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pump_duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dump_duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ret_5m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    ret_15m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    ret_30m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    ret_60m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    ret_120m_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    label: Mapped[str | None] = mapped_column(
        SAEnum("XA", "BAY_TIEP", "VUA_LEN_VUA_XA", "DI_NGANG", name="signal_label"),
        nullable=True,
    )
    outcome_evaluated_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    __table_args__ = (
        UniqueConstraint("signal_id", "strategy", name="uq_sig_strategy"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    signal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    strategy: Mapped[str] = mapped_column(
        SAEnum("A_IMMEDIATE", "B_CONFIRM", name="paper_strategy"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(
        SAEnum(
            "ARMED", "OPEN", "CLOSED", "EXPIRED", "CANCELLED", name="paper_status"
        ),
        nullable=False,
    )
    armed_until: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    confirmed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    opened_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    entry_ref_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    entry_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    tp_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    expires_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    peak_ref_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    notional_usd: Mapped[float] = mapped_column(Double, nullable=False, default=100.0)
    fees_usd: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    slippage_usd: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    funding_usd: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    funding_events: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True
    )
    closed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    exit_ref_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Double, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(
        SAEnum("TP", "SL", "TIME", name="paper_exit_reason"), nullable=True
    )
    pnl_pct_gross: Mapped[float | None] = mapped_column(Double, nullable=True)
    pnl_pct_net: Mapped[float | None] = mapped_column(Double, nullable=True)
    pnl_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    mfe_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    mae_pct: Mapped[float | None] = mapped_column(Double, nullable=True)
    last_processed_bar: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class FundingQuoteRow(Base):
    __tablename__ = "funding_quotes"

    symbol: Mapped[str] = mapped_column(String(24), primary_key=True)
    ts_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    mark_price: Mapped[float] = mapped_column(Double, nullable=False)
    funding_rate: Mapped[float] = mapped_column(Double, nullable=False)


class PaperSkip(Base):
    __tablename__ = "paper_skips"
    __table_args__ = (
        UniqueConstraint("signal_id", "strategy", name="uq_skip_sig_strategy"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    strategy: Mapped[str] = mapped_column(
        SAEnum("A_IMMEDIATE", "B_CONFIRM", name="paper_skip_strategy"),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(96), nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(
        SAEnum(
            "PUMP",
            "DUMP_CONFIRM",
            "PAPER",
            "OUTCOME",
            "DAILY",
            "TEST",
            "SYSTEM",
            "ANALYSIS",
            name="notification_kind",
        ),
        nullable=False,
    )
    signal_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    chat_id: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        SAEnum("PENDING", "SENT", "FAILED", "EXPIRED", name="notification_status"),
        nullable=False,
        default="PENDING",
    )
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    next_attempt_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    expires_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sent_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class AppSetting(Base):
    __tablename__ = "app_settings"

    k: Mapped[str] = mapped_column(String(64), primary_key=True)
    v: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ApiState(Base):
    __tablename__ = "api_state"

    k: Mapped[str] = mapped_column(String(64), primary_key=True)
    v: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SignalNearMiss(Base):
    __tablename__ = "signal_near_misses"
    __table_args__ = (
        UniqueConstraint("symbol", "bar_open_time", name="uq_nm"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(24), nullable=False)
    bar_open_time: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trigger_time: Mapped[int] = mapped_column(BigInteger, nullable=False)
    score: Mapped[float | None] = mapped_column(Double, nullable=True)
    failed_conditions: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CollectorState(Base):
    __tablename__ = "collector_state"

    symbol: Mapped[str] = mapped_column(String(24), primary_key=True)
    tier: Mapped[str] = mapped_column(
        SAEnum("COLD", "WARM", "HOT", name="collector_tier"),
        nullable=False,
        default="COLD",
    )
    last_closed_open_time: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_poll_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    backfill_done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class CoinMapping(Base):
    __tablename__ = "coin_mapping"

    base_asset: Mapped[str] = mapped_column(String(24), primary_key=True)
    normalized_base: Mapped[str | None] = mapped_column(String(24), nullable=True)
    token_source: Mapped[str] = mapped_column(
        SAEnum("alpha", "spot", "manual", name="coin_mapping_source"),
        nullable=False,
    )
    token_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    chain_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contract_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contract_multiplier: Mapped[float] = mapped_column(
        Double, nullable=False, default=1.0
    )
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class TokenInfoCache(Base):
    __tablename__ = "token_info_cache"

    source: Mapped[str] = mapped_column(
        SAEnum("alpha_list", "asset_products", name="token_info_source"),
        primary_key=True,
    )
    fetched_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    payload_meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class JobRun(Base):
    __tablename__ = "job_runs"

    job: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_ok_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class MyTrade(Base):
    __tablename__ = "my_trades"

    trade_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(24), nullable=False)
    side: Mapped[str | None] = mapped_column(String(8), nullable=True)
    price: Mapped[float | None] = mapped_column(Double, nullable=True)
    qty: Mapped[float | None] = mapped_column(Double, nullable=True)
    quote_qty: Mapped[float | None] = mapped_column(Double, nullable=True)
    realized_pnl: Mapped[float | None] = mapped_column(Double, nullable=True)
    commission: Mapped[float | None] = mapped_column(Double, nullable=True)
    time: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    order_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    raw: Mapped[Any | None] = mapped_column("raw", JSON, nullable=True)


class ExternalAssetMap(Base):
    __tablename__ = "external_asset_map"

    base_asset: Mapped[str] = mapped_column(String(24), primary_key=True)
    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chain_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contract_address: Mapped[str | None] = mapped_column(String(128), nullable=True)
    match_status: Mapped[str] = mapped_column(
        SAEnum(
            "matched", "ambiguous", "unmatched", name="external_match_status"
        ),
        nullable=False,
    )
    confidence: Mapped[float | None] = mapped_column(Double, nullable=True)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ExternalSnapshot(Base):
    __tablename__ = "external_snapshot"
    __table_args__ = (
        UniqueConstraint("signal_id", "provider", name="uq_ext_signal_provider"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    symbol: Mapped[str] = mapped_column(String(24), nullable=False)
    base_asset: Mapped[str] = mapped_column(String(24), nullable=False)
    fetched_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    match_status: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    venues: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    dex_pools: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    risk_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    missing_data: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class SignalAnalysis(Base):
    __tablename__ = "signal_analysis"

    signal_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider: Mapped[str | None] = mapped_column(String(24), nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(24), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    risk_level: Mapped[str | None] = mapped_column(
        SAEnum("LOW", "MEDIUM", "HIGH", "UNKNOWN", name="analysis_risk_level"),
        nullable=True,
    )
    risk_score: Mapped[float | None] = mapped_column(Double, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    reasons: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    missing_data: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(
        SAEnum("DONE", "FAILED", "SKIPPED", name="analysis_status"),
        nullable=False,
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Double, nullable=True)


class AiChatSession(Base):
    __tablename__ = "ai_chat_sessions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    system_prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class AiChatMessage(Base):
    __tablename__ = "ai_chat_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    citations: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Double, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class AiChatToolCall(Base):
    __tablename__ = "ai_chat_tool_calls"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    args: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
