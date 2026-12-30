"""Cấu hình ứng dụng (P0).

- Đọc mặc định từ biến môi trường / file .env bằng pydantic-settings.
- Validate kiểu + khoảng giá trị khi khởi tạo và khi có override.
- Hỗ trợ override từ bảng `app_settings` (JSON) và hot-reload (mặc định 10s).
- Các hằng số cố định của v1 (OUTCOME_HORIZON_MIN=120,
  PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN=120) không được override.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote_plus, urlparse

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DAILY_TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"


class Settings(BaseSettings):
    """Toàn bộ tham số của hệ thống (tên env khớp .env.example)."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    # ------------------------------------------------------------------
    # 0) Hạ tầng / Docker / Web
    # ------------------------------------------------------------------
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        "INFO", alias="LOG_LEVEL"
    )

    mysql_database: str = Field(..., alias="MYSQL_DATABASE", min_length=1)
    mysql_user: str = Field(..., alias="MYSQL_USER", min_length=1)
    mysql_password: str = Field(..., alias="MYSQL_PASSWORD", min_length=1, repr=False)
    mysql_root_password: str = Field(
        ..., alias="MYSQL_ROOT_PASSWORD", min_length=1, repr=False
    )
    database_url: str | None = Field(None, alias="DATABASE_URL", repr=False)

    web_username: str = Field(..., alias="WEB_USERNAME", min_length=1)
    web_password: str = Field(..., alias="WEB_PASSWORD", min_length=1, repr=False)
    public_base_url: str = Field("http://localhost:8080", alias="PUBLIC_BASE_URL")

    # ------------------------------------------------------------------
    # 1) Universe & market cap
    # ------------------------------------------------------------------
    mcap_min_usd: float = Field(1_000_000, alias="MCAP_MIN_USD", gt=0)
    mcap_max_usd: float = Field(500_000_000, alias="MCAP_MAX_USD", gt=0)
    mcap_hysteresis_pct: float = Field(20.0, alias="MCAP_HYSTERESIS_PCT", ge=0, le=50)
    min_qv24_usd: float = Field(1_000_000, alias="MIN_QV24_USD", ge=0)
    token_info_refresh_min: int = Field(
        180, alias="TOKEN_INFO_REFRESH_MIN", ge=60, le=360
    )

    use_oi_proxy_for_unknown: bool = Field(False, alias="USE_OI_PROXY_FOR_UNKNOWN")
    oi_proxy_min_usd: float = Field(300_000, alias="OI_PROXY_MIN_USD", ge=0)
    oi_proxy_max_usd: float = Field(30_000_000, alias="OI_PROXY_MAX_USD", gt=0)
    alert_unknown_mcap: bool = Field(False, alias="ALERT_UNKNOWN_MCAP")

    enable_private_account: bool = Field(False, alias="ENABLE_PRIVATE_ACCOUNT")
    private_api_poll_sec: int = Field(20, alias="PRIVATE_API_POLL_SEC", ge=5, le=300)
    binance_api_key: str = Field("", alias="BINANCE_API_KEY", repr=False)
    binance_api_secret: str = Field("", alias="BINANCE_API_SECRET", repr=False)

    telegram_bot_token: str = Field("", alias="TELEGRAM_BOT_TOKEN", repr=False)
    telegram_chat_id: str = Field("", alias="TELEGRAM_CHAT_ID")

    # ------------------------------------------------------------------
    # 2) Polling & rate limit
    # ------------------------------------------------------------------
    rest_weight_budget_per_min: int = Field(
        1100, alias="REST_WEIGHT_BUDGET_PER_MIN", ge=100, le=2400
    )
    rest_reserve_weight_per_min: int = Field(
        100, alias="REST_RESERVE_WEIGHT_PER_MIN", ge=0, le=1200
    )
    prod_weight_budget_per_min: int = Field(
        700, alias="PROD_WEIGHT_BUDGET_PER_MIN", ge=1, le=2400
    )
    adhoc_weight_budget_per_min: int = Field(
        300, alias="ADHOC_WEIGHT_BUDGET_PER_MIN", ge=0, le=1200
    )
    adhoc_max_weight_per_run: int = Field(
        600, alias="ADHOC_MAX_WEIGHT_PER_RUN", ge=0, le=100000
    )
    ban_cooldown_extra_sec: int = Field(
        60, alias="BAN_COOLDOWN_EXTRA_SEC", ge=0, le=3600
    )
    ban_max_wait_min: int = Field(60, alias="BAN_MAX_WAIT_MIN", ge=1, le=1440)
    rate_limit_jitter_sec: int = Field(
        5, alias="RATE_LIMIT_JITTER_SEC", ge=0, le=60
    )
    resume_after_ban_factor: float = Field(
        0.5, alias="RESUME_AFTER_BAN_FACTOR", gt=0, le=1
    )
    resume_ramp_min: int = Field(10, alias="RESUME_RAMP_MIN", ge=0, le=60)
    rest_max_concurrency: int = Field(8, alias="REST_MAX_CONCURRENCY", ge=1, le=32)
    poll_cold_sec: int = Field(60, alias="POLL_COLD_SEC", ge=1, le=3600)
    poll_warm_sec: int = Field(15, alias="POLL_WARM_SEC", ge=1, le=3600)
    poll_hot_sec: int = Field(5, alias="POLL_HOT_SEC", ge=1, le=3600)
    warm_chg_15m_pct: float = Field(1.5, alias="WARM_CHG_15M_PCT", gt=0, le=100)
    warm_vol_15m_x: float = Field(3.0, alias="WARM_VOL_15M_X", gt=0, le=1000)
    hot_ttl_min: int = Field(30, alias="HOT_TTL_MIN", ge=1, le=1440)
    b_confirm_max_lag_sec: int = Field(
        30, alias="B_CONFIRM_MAX_LAG_SEC", ge=1, le=600
    )
    backfill_minutes: int = Field(240, alias="BACKFILL_MINUTES", ge=65, le=1440)
    ws_reconnect_max_sec: int = Field(
        30, alias="WS_RECONNECT_MAX_SEC", ge=1, le=300
    )
    ws_stale_sec: int = Field(60, alias="WS_STALE_SEC", ge=5, le=600)
    # ------------------------------------------------------------------
    # 2b) Vận hành: retention, housekeeping & cảnh báo hệ thống
    # ------------------------------------------------------------------
    klines_retention_days: int = Field(
        60, alias="KLINES_RETENTION_DAYS", ge=45, le=60
    )
    near_miss_retention_days: int = Field(
        30, alias="NEAR_MISS_RETENTION_DAYS", ge=1, le=365
    )
    external_context_retention_days: int = Field(
        90, alias="EXTERNAL_CONTEXT_RETENTION_DAYS", ge=1, le=3650
    )
    housekeeping_interval_min: int = Field(
        60, alias="HOUSEKEEPING_INTERVAL_MIN", ge=5, le=1440
    )
    health_alert_interval_min: int = Field(
        10, alias="HEALTH_ALERT_INTERVAL_MIN", ge=1, le=1440
    )
    ws_alert_stale_sec: int = Field(
        300, alias="WS_ALERT_STALE_SEC", ge=60, le=3600
    )
    notify_stuck_alert_sec: int = Field(
        300, alias="NOTIFY_STUCK_ALERT_SEC", ge=60, le=3600
    )
    bapi_cache_alert_hours: int = Field(
        24, alias="BAPI_CACHE_ALERT_HOURS", ge=1, le=168
    )

    # ------------------------------------------------------------------
    # 3) Tín hiệu
    # ------------------------------------------------------------------
    sig_chg_5m_min_pct: float = Field(
        4.0, alias="SIG_CHG_5M_MIN_PCT", gt=0, le=100
    )
    sig_vol_ratio_5m_min: float = Field(
        10.0, alias="SIG_VOL_RATIO_5M_MIN", gt=0, le=100_000
    )
    sig_taker_buy_5m_min: float = Field(
        0.65, alias="SIG_TAKER_BUY_5M_MIN", ge=0, le=1
    )
    sig_min_qv_5m_usd: float = Field(30_000, alias="SIG_MIN_QV_5M_USD", ge=0)
    sig_cooldown_min: int = Field(120, alias="SIG_COOLDOWN_MIN", ge=1, le=1440)
    sig_max_leg_min: int = Field(120, alias="SIG_MAX_LEG_MIN", ge=1, le=240)
    sig_leg_lookback_min: int = Field(
        240, alias="SIG_LEG_LOOKBACK_MIN", ge=65, le=1440
    )
    sig_leg_base_band_pct: float = Field(
        2.0, alias="SIG_LEG_BASE_BAND_PCT", gt=0, le=20
    )
    sig_min_leg_gain_pct: float = Field(
        5.0, alias="SIG_MIN_LEG_GAIN_PCT", ge=0, le=100
    )
    sig_require_new_leg: bool = Field(True, alias="SIG_REQUIRE_NEW_LEG")
    sig_max_latency_sec: int = Field(
        120, alias="SIG_MAX_LATENCY_SEC", ge=1, le=600
    )
    sig_extended_24h_pct: float = Field(
        40.0, alias="SIG_EXTENDED_24H_PCT", ge=0, le=1000
    )
    sig_max_alerts_per_hour: int = Field(
        20, alias="SIG_MAX_ALERTS_PER_HOUR", ge=0, le=1000
    )
    sig_min_score_to_alert: float = Field(
        0, alias="SIG_MIN_SCORE_TO_ALERT", ge=0, le=100
    )
    flag_funding_neg: float = Field(-0.2, alias="FLAG_FUNDING_NEG", ge=-100, le=0)
    flag_basis_neg: float = Field(-3.0, alias="FLAG_BASIS_NEG", ge=-100, le=0)

    # ------------------------------------------------------------------
    # 4) Outcome & paper
    # ------------------------------------------------------------------
    outcome_horizon_min: int = Field(120, alias="OUTCOME_HORIZON_MIN", ge=120, le=120)
    outcome_up_pct: float = Field(5.0, alias="OUTCOME_UP_PCT", gt=0, le=100)
    outcome_dump_pct: float = Field(5.0, alias="OUTCOME_DUMP_PCT", gt=0, le=100)
    outcome_dump_below_entry_pct: float = Field(
        2.0, alias="OUTCOME_DUMP_BELOW_ENTRY_PCT", gt=0, le=100
    )

    paper_notional_usd: float = Field(100.0, alias="PAPER_NOTIONAL_USD", gt=0)
    paper_fee_rate: float = Field(0.0005, alias="PAPER_FEE_RATE", ge=0, le=0.01)
    paper_slippage_rate: float = Field(
        0.0010, alias="PAPER_SLIPPAGE_RATE", ge=0, le=0.05
    )
    paper_tp_pct: float = Field(5.0, alias="PAPER_TP_PCT", gt=0, le=100)
    paper_max_hold_min: int = Field(60, alias="PAPER_MAX_HOLD_MIN", ge=1, le=1440)
    paper_hard_timeout_from_signal_min: int = Field(
        120, alias="PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN", ge=120, le=120
    )
    a_stop_buffer_pct: float = Field(1.0, alias="A_STOP_BUFFER_PCT", ge=0, le=100)
    b_arm_min: int = Field(90, alias="B_ARM_MIN", ge=1, le=120)
    b_drawdown_pct: float = Field(2.0, alias="B_DRAWDOWN_PCT", gt=0, le=100)
    b_taker_buy_3m_max: float = Field(0.45, alias="B_TAKER_BUY_3M_MAX", ge=0, le=1)
    b_stop_buffer_pct: float = Field(0.5, alias="B_STOP_BUFFER_PCT", ge=0, le=100)
    paper_max_open_per_strategy: int = Field(
        0, alias="PAPER_MAX_OPEN_PER_STRATEGY", ge=0, le=1000
    )
    paper_b_filter_risk: bool = Field(False, alias="PAPER_B_FILTER_RISK")

    # ------------------------------------------------------------------
    # 5) Telegram
    # ------------------------------------------------------------------
    tg_notify_pump: bool = Field(True, alias="TG_NOTIFY_PUMP")
    tg_notify_dump_confirm: bool = Field(True, alias="TG_NOTIFY_DUMP_CONFIRM")
    tg_notify_paper: bool = Field(False, alias="TG_NOTIFY_PAPER")
    tg_notify_outcome: bool = Field(False, alias="TG_NOTIFY_OUTCOME")
    tg_daily_digest: bool = Field(True, alias="TG_DAILY_DIGEST")
    tg_daily_at_vn: str = Field(
        "07:05", alias="TG_DAILY_AT_VN", pattern=DAILY_TIME_PATTERN
    )
    tg_max_msg_per_sec: float = Field(
        1.0, alias="TG_MAX_MSG_PER_SEC", gt=0, le=30
    )
    tg_alert_ttl_sec: int = Field(600, alias="TG_ALERT_TTL_SEC", ge=1, le=86400)
    tg_notify_system: bool = Field(False, alias="TG_NOTIFY_SYSTEM")

    # ------------------------------------------------------------------
    # 5b) Phân tích AI sau tín hiệu (OpenCode Go — tùy chọn, không ảnh hưởng alert)
    # ------------------------------------------------------------------
    enable_ai_analysis: bool = Field(False, alias="ENABLE_AI_ANALYSIS")
    ai_provider: str = Field("opencode-go", alias="AI_PROVIDER", min_length=1)
    ai_base_url: str = Field(
        "https://opencode.ai/inference/go", alias="AI_BASE_URL"
    )
    ai_model: str = Field(
        "deepseek-v4.1-flash", alias="AI_MODEL", min_length=1
    )
    ai_api_key: str = Field("", alias="AI_API_KEY", repr=False)
    ai_timeout_sec: float = Field(20.0, alias="AI_TIMEOUT_SEC", ge=1, le=120)
    ai_max_calls_per_day: int = Field(
        100, alias="AI_MAX_CALLS_PER_DAY", ge=0, le=10000
    )
    ai_prompt_version: str = Field("v1", alias="AI_PROMPT_VERSION", min_length=1)

    # External enrichment đa sàn (P6 — không ảnh hưởng alert/paper/outcome)
    enable_signal_context: bool = Field(True, alias="ENABLE_SIGNAL_CONTEXT")
    external_data_enabled: bool = Field(True, alias="EXTERNAL_DATA_ENABLED")
    external_provider_order: str = Field(
        "coinpaprika,dexscreener", alias="EXTERNAL_PROVIDER_ORDER", min_length=1
    )
    external_timeout_sec: float = Field(
        10.0, alias="EXTERNAL_TIMEOUT_SEC", ge=1, le=60
    )
    external_cache_min: int = Field(
        30, alias="EXTERNAL_CACHE_MIN", ge=1, le=1440
    )
    external_max_requests_per_min: int = Field(
        30, alias="EXTERNAL_MAX_REQUESTS_PER_MIN", ge=1, le=600
    )
    coinpaprika_api_key: str = Field("", alias="COINPAPRIKA_API_KEY", repr=False)
    coingecko_api_key: str = Field("", alias="COINGECKO_API_KEY", repr=False)
    dexscreener_api_key: str = Field("", alias="DEXSCREENER_API_KEY", repr=False)
    tg_notify_analysis: bool = Field(False, alias="TG_NOTIFY_ANALYSIS")

    # AI Chat tổng quát (P6-11→P6-16, free-form, read-only, tắt mặc định trong code)
    enable_ai_chat: bool = Field(False, alias="ENABLE_AI_CHAT")
    ai_chat_model: str = Field("", alias="AI_CHAT_MODEL")
    ai_chat_max_tokens: int = Field(
        4096, alias="AI_CHAT_MAX_TOKENS", ge=128, le=32768
    )
    ai_chat_max_tool_steps: int = Field(
        12, alias="AI_CHAT_MAX_TOOL_STEPS", ge=1, le=50
    )
    ai_chat_web_enabled: bool = Field(True, alias="AI_CHAT_WEB_ENABLED")
    ai_chat_max_calls_per_day: int = Field(
        300, alias="AI_CHAT_MAX_CALLS_PER_DAY", ge=0, le=100000
    )
    ai_chat_system_prompt_file: str = Field(
        "docs/prompts/ai_chat_system.md",
        alias="AI_CHAT_SYSTEM_PROMPT_FILE",
        min_length=1,
    )

    # ------------------------------------------------------------------
    # 6) Connectivity checks (Binance REST/WS + Telegram)
    # ------------------------------------------------------------------
    binance_fapi_base_url: str = Field(
        "https://fapi.binance.com", alias="BINANCE_FAPI_BASE_URL"
    )
    # Từ 2026-04-23 Binance USDⓈ-M tách WS theo route (/public, /market, /private);
    # !markPrice@arr@1s thuộc /market, kết nối root không route sẽ im lặng không có data.
    binance_ws_base_url: str = Field(
        "wss://fstream.binance.com/market", alias="BINANCE_WS_BASE_URL"
    )
    telegram_api_base_url: str = Field(
        "https://api.telegram.org", alias="TELEGRAM_API_BASE_URL"
    )
    connectivity_timeout_sec: float = Field(
        8.0, alias="CONNECTIVITY_TIMEOUT_SEC", ge=1, le=60
    )
    connectivity_cache_sec: int = Field(
        300, alias="CONNECTIVITY_CACHE_SEC", ge=15, le=3600
    )

    # ------------------------------------------------------------------
    # Validators
    # ------------------------------------------------------------------
    @field_validator(
        "public_base_url",
        "binance_fapi_base_url",
        "telegram_api_base_url",
        "ai_base_url",
    )
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("URL phải là http(s):// có hostname hợp lệ")
        return value

    @field_validator("binance_ws_base_url")
    @classmethod
    def _validate_ws_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
            raise ValueError("BINANCE_WS_BASE_URL phải là ws(s):// có hostname hợp lệ")
        return value

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> "Settings":
        if self.mcap_max_usd <= self.mcap_min_usd:
            raise ValueError("MCAP_MAX_USD phải lớn hơn MCAP_MIN_USD")
        if self.oi_proxy_max_usd <= self.oi_proxy_min_usd:
            raise ValueError("OI_PROXY_MAX_USD phải lớn hơn OI_PROXY_MIN_USD")
        if self.rest_reserve_weight_per_min >= self.rest_weight_budget_per_min:
            raise ValueError(
                "REST_RESERVE_WEIGHT_PER_MIN phải nhỏ hơn REST_WEIGHT_BUDGET_PER_MIN"
            )
        if self.rest_reserve_weight_per_min <= 0:
            raise ValueError("REST_RESERVE_WEIGHT_PER_MIN phải > 0")
        if (
            self.prod_weight_budget_per_min
            + self.rest_reserve_weight_per_min
            + self.adhoc_weight_budget_per_min
            != self.rest_weight_budget_per_min
        ):
            raise ValueError(
                "PROD_WEIGHT_BUDGET_PER_MIN + REST_RESERVE_WEIGHT_PER_MIN + "
                "ADHOC_WEIGHT_BUDGET_PER_MIN phải bằng REST_WEIGHT_BUDGET_PER_MIN"
            )
        if self.prod_weight_budget_per_min <= 0:
            raise ValueError("PROD_WEIGHT_BUDGET_PER_MIN phải > 0")
        if self.resume_ramp_min > 60:
            raise ValueError("RESUME_RAMP_MIN phải <= 60")
        if not (self.poll_hot_sec <= self.poll_warm_sec <= self.poll_cold_sec):
            raise ValueError(
                "Chu kỳ poll phải thỏa: POLL_HOT_SEC <= POLL_WARM_SEC <= POLL_COLD_SEC"
            )
        if self.b_arm_min >= self.paper_hard_timeout_from_signal_min:
            raise ValueError(
                "B_ARM_MIN phải nhỏ hơn PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN"
            )
        return self

    @property
    def sqlalchemy_database_url(self) -> str:
        """URL kết nối MySQL; ưu tiên DATABASE_URL do Docker truyền vào."""
        if self.database_url:
            return self.database_url
        user = quote_plus(self.mysql_user)
        password = quote_plus(self.mysql_password)
        database = quote_plus(self.mysql_database)
        return f"mysql+aiomysql://{user}:{password}@mysql:3306/{database}?charset=utf8mb4"

    def public_dict(self) -> dict[str, Any]:
        """Cấu hình an toàn để hiển thị/log (che toàn bộ secret)."""
        secret_fields = {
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
        data = self.model_dump()
        for key in secret_fields:
            if key in data and data[key]:
                data[key] = "***"
        return data


# ---------------------------------------------------------------------------
# DB override (app_settings) + hot-reload
# ---------------------------------------------------------------------------
_ENV_KEY_TO_FIELD: dict[str, str] = {
    (field.alias or name).upper(): name for name, field in Settings.model_fields.items()
}

# Các khóa không cho phép sửa qua app_settings (hạ tầng/bảo mật/hằng số v1).
IMMUTABLE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "TZ",
        "LOG_LEVEL",
        "MYSQL_DATABASE",
        "MYSQL_USER",
        "MYSQL_PASSWORD",
        "MYSQL_ROOT_PASSWORD",
        "DATABASE_URL",
        "WEB_USERNAME",
        "WEB_PASSWORD",
        "PUBLIC_BASE_URL",
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "ENABLE_PRIVATE_ACCOUNT",
        "PRIVATE_API_POLL_SEC",
        "BINANCE_FAPI_BASE_URL",
        "BINANCE_WS_BASE_URL",
        "TELEGRAM_API_BASE_URL",
        "AI_PROVIDER",
        "AI_BASE_URL",
        "AI_API_KEY",
        "AI_MODEL",
        "AI_CHAT_SYSTEM_PROMPT_FILE",
        "ENABLE_AI_ANALYSIS",
        "COINPAPRIKA_API_KEY",
        "COINGECKO_API_KEY",
        "DEXSCREENER_API_KEY",
        "CONNECTIVITY_TIMEOUT_SEC",
        "CONNECTIVITY_CACHE_SEC",
        "OUTCOME_HORIZON_MIN",
        "PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN",
    }
)

OVERRIDABLE_ENV_KEYS: frozenset[str] = frozenset(
    key for key in _ENV_KEY_TO_FIELD if key not in IMMUTABLE_ENV_KEYS
)


class SettingsManager:
    """Giữ Settings hiện hành; nạp override từ app_settings và hot-reload."""

    def __init__(self, base: Settings) -> None:
        self._base = base
        self._current = base
        self._override_loader: Callable[[], Awaitable[Mapping[str, Any]]] | None = None
        self._lock = asyncio.Lock()
        self._active_override_keys: tuple[str, ...] = ()

    @property
    def current(self) -> Settings:
        return self._current

    @property
    def base(self) -> Settings:
        return self._base

    @property
    def active_override_keys(self) -> tuple[str, ...]:
        return self._active_override_keys

    def set_override_loader(
        self, loader: Callable[[], Awaitable[Mapping[str, Any]]] | None
    ) -> None:
        self._override_loader = loader

    def apply_overrides(self, overrides: Mapping[str, Any] | None) -> bool:
        """Áp dụng dict {ENV_KEY: value}; trả True nếu cấu hình hiện hành đổi.

        Khóa lạ / khóa immutable bị bỏ qua; value sai kiểu/khoảng làm hủy toàn bộ
        đợt override và giữ cấu hình hiện tại (fail-closed, có log).
        """
        overrides = overrides or {}
        candidate: dict[str, Any] = {}
        ignored: list[str] = []
        for raw_key, value in overrides.items():
            key = str(raw_key).strip().upper()
            field_name = _ENV_KEY_TO_FIELD.get(key)
            if field_name is None or key in IMMUTABLE_ENV_KEYS:
                ignored.append(key)
                continue
            candidate[field_name] = value

        if ignored:
            logger.warning(
                "Ignored non-overridable/unknown settings keys",
                extra={"job": "config", "context": {"keys": ignored}},
            )

        merged = self._base.model_dump()
        merged.update(candidate)
        try:
            new_settings = Settings.model_validate(merged)
        except ValidationError as exc:
            logger.warning(
                "Rejected invalid settings overrides; keeping current settings",
                extra={
                    "job": "config",
                    "context": {"errors": exc.errors(include_url=False)},
                },
            )
            return False

        changed = new_settings != self._current
        self._current = new_settings
        self._active_override_keys = tuple(sorted(candidate))
        if changed:
            logger.info(
                "Applied settings overrides",
                extra={
                    "job": "config",
                    "context": {"keys": sorted(candidate)},
                },
            )
        return changed

    async def reload(self) -> bool:
        """Đọc lại override từ loader (DB). Trả True nếu cấu hình đổi."""
        loader = self._override_loader
        if loader is None:
            return False
        async with self._lock:
            try:
                overrides = await loader()
            except Exception:
                logger.exception(
                    "Failed to load settings overrides from DB; keeping current settings",
                    extra={"job": "config"},
                )
                return False
            return self.apply_overrides(overrides)


async def config_hot_reload_loop(
    manager: SettingsManager, interval_sec: float = 10.0
) -> None:
    """Task nền: reload app_settings mỗi interval_sec giây."""
    while True:
        await asyncio.sleep(interval_sec)
        try:
            await manager.reload()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Unexpected error in config hot-reload loop", extra={"job": "config"}
            )
