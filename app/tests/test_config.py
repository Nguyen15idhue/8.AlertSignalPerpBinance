from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from app.config import (
    ENV_FILE,
    OVERRIDABLE_ENV_KEYS,
    ROOT_DIR,
    Settings,
    SettingsManager,
    config_hot_reload_loop,
)

ENV_EXAMPLE = ROOT_DIR / ".env.example"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def _env_keys(path):
    keys = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        keys.append(stripped.split("=", 1)[0].strip())
    return keys


def test_env_example_and_env_have_same_keys_and_every_key_has_comment():
    example_keys = _env_keys(ENV_EXAMPLE)
    env_keys = _env_keys(ROOT_DIR / ".env")
    assert example_keys == env_keys
    assert len(example_keys) == len(set(example_keys))

    for path in (ENV_EXAMPLE, ROOT_DIR / ".env"):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            previous = index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            assert previous >= 0 and lines[previous].strip().startswith("#"), (
                f"{path.name}: biến {stripped.split('=', 1)[0]} chưa có chú thích"
            )


def test_every_env_key_maps_to_settings_field():
    example_keys = set(_env_keys(ENV_EXAMPLE))
    aliases = {
        (field.alias or name).upper() for name, field in Settings.model_fields.items()
    }
    # TZ là biến dành cho container, không phải field ứng dụng.
    assert example_keys - aliases == {"TZ"}


def test_defaults_and_fixed_constants():
    settings = make_settings()
    assert settings.outcome_horizon_min == 120
    assert settings.paper_hard_timeout_from_signal_min == 120
    assert settings.rest_weight_budget_per_min == 1100
    assert settings.rest_reserve_weight_per_min == 100
    assert settings.prod_weight_budget_per_min == 700
    assert settings.adhoc_weight_budget_per_min == 300
    assert settings.adhoc_max_weight_per_run == 600
    assert settings.ban_cooldown_extra_sec == 60
    assert settings.ban_max_wait_min == 60
    assert settings.rate_limit_jitter_sec == 5
    assert settings.resume_after_ban_factor == 0.5
    assert settings.resume_ramp_min == 10
    assert settings.sig_leg_lookback_min == 240
    assert settings.paper_max_open_per_strategy == 0
    assert settings.paper_b_filter_risk is False
    assert settings.telegram_chat_id == ""
    assert settings.binance_fapi_base_url == "https://fapi.binance.com"
    assert settings.enable_ai_analysis is False
    assert settings.ai_provider == "opencode-go"
    assert settings.ai_base_url == "https://opencode.ai/inference/go"
    assert settings.ai_model == "deepseek-v4.1-flash"
    assert settings.ai_timeout_sec == 20.0
    assert settings.ai_max_calls_per_day == 100
    assert settings.ai_prompt_version == "v1"
    assert "change_me_mysql_password" not in repr(settings)
    assert "change_me_web_password" not in repr(settings)
    assert settings.enable_signal_context is True
    assert settings.external_data_enabled is True
    assert settings.external_provider_order == "coinpaprika,dexscreener"
    assert settings.external_timeout_sec == 10.0
    assert settings.external_cache_min == 30
    assert settings.external_max_requests_per_min == 30
    assert settings.tg_notify_analysis is False
    assert settings.enable_ai_chat is False
    assert settings.ai_chat_model == ""
    assert settings.ai_chat_max_tokens == 4096
    assert settings.ai_chat_max_tool_steps == 12
    assert settings.ai_chat_web_enabled is True
    assert settings.ai_chat_max_calls_per_day == 300
    assert settings.ai_chat_system_prompt_file == "docs/prompts/ai_chat_system.md"


def test_public_dict_masks_secrets():
    settings = make_settings(
        ai_api_key="oc_sk_test_secret",
        coinpaprika_api_key="cp_secret",
        coingecko_api_key="cg_secret",
        dexscreener_api_key="ds_secret",
    )
    public = settings.public_dict()
    for key in (
        "mysql_password",
        "mysql_root_password",
        "web_password",
        "ai_api_key",
        "coinpaprika_api_key",
        "coingecko_api_key",
        "dexscreener_api_key",
    ):
        assert public[key] == "***"
    assert public["web_username"] == "admin"


@pytest.mark.parametrize(
    "overrides",
    [
        {"rest_max_concurrency": 0},
        {"outcome_horizon_min": 60},
        {"paper_hard_timeout_from_signal_min": 60},
        {"poll_hot_sec": 20},  # > poll_warm_sec 15
        {"mcap_max_usd": 500_000},
        {"b_arm_min": 120},  # phải < hard timeout 120
        {"web_password": ""},
        {"sig_taker_buy_5m_min": 1.5},
        {"telegram_api_base_url": "ftp://example.com"},
        {"telegram_api_base_url": "https://"},
        {"binance_ws_base_url": "https://example.com"},
        {"binance_ws_base_url": "wss://"},
        {"rest_reserve_weight_per_min": 1100},
        {"prod_weight_budget_per_min": 800},  # 800+100+300 != 1100
        {"resume_after_ban_factor": 0},
        {"ban_max_wait_min": 0},
        {"resume_ramp_min": 61},
    ],
)
def test_invalid_settings_rejected(overrides):
    with pytest.raises(ValidationError):
        make_settings(**overrides)


def test_environment_overrides_dotenv(monkeypatch):
    monkeypatch.setenv("SIG_CHG_5M_MIN_PCT", "4.5")
    settings = Settings(_env_file=str(ENV_EXAMPLE))
    assert settings.sig_chg_5m_min_pct == 4.5


def test_settings_manager_apply_overrides_and_reject_invalid():
    manager = SettingsManager(make_settings())
    assert manager.apply_overrides({"SIG_CHG_5M_MIN_PCT": 5.5}) is True
    assert manager.current.sig_chg_5m_min_pct == 5.5

    # Khóa immutable bị bỏ qua: chỉ còn nó trong bộ override -> quay về base
    assert manager.apply_overrides({"OUTCOME_HORIZON_MIN": 60}) is True
    assert manager.current.outcome_horizon_min == 120
    assert manager.current.sig_chg_5m_min_pct == 4.0

    # Giá trị sai khoảng làm bỏ toàn bộ đợt override, giữ cấu hình hiện tại
    assert manager.apply_overrides({"SIG_CHG_5M_MIN_PCT": -1}) is False
    assert manager.current.sig_chg_5m_min_pct == 4.0

    # Khóa lạ bị bỏ qua, khóa hợp lệ vẫn áp dụng
    assert manager.apply_overrides({"UNKNOWN_KEY": 1, "SIG_TAKER_BUY_5M_MIN": 0.7})
    assert manager.current.sig_taker_buy_5m_min == 0.7
    # apply_overrides là thay thế toàn bộ tập override (DB là nguồn đầy đủ)
    assert manager.current.sig_chg_5m_min_pct == 4.0


def test_settings_manager_override_key_sets():
    assert "SIG_CHG_5M_MIN_PCT" in OVERRIDABLE_ENV_KEYS
    assert "OUTCOME_HORIZON_MIN" not in OVERRIDABLE_ENV_KEYS
    assert "MYSQL_PASSWORD" not in OVERRIDABLE_ENV_KEYS
    assert "TELEGRAM_BOT_TOKEN" not in OVERRIDABLE_ENV_KEYS
    assert "AI_API_KEY" not in OVERRIDABLE_ENV_KEYS
    assert "AI_BASE_URL" not in OVERRIDABLE_ENV_KEYS


@pytest.mark.asyncio
async def test_settings_manager_reload_and_failure_keeps_current():
    manager = SettingsManager(make_settings())
    state = {"calls": 0, "value": 4.2}

    async def loader():
        state["calls"] += 1
        return {"SIG_CHG_5M_MIN_PCT": state["value"]}

    manager.set_override_loader(loader)
    assert await manager.reload() is True
    assert manager.current.sig_chg_5m_min_pct == 4.2

    async def broken_loader():
        raise RuntimeError("db down")

    manager.set_override_loader(broken_loader)
    assert await manager.reload() is False
    assert manager.current.sig_chg_5m_min_pct == 4.2


@pytest.mark.asyncio
async def test_config_hot_reload_loop_calls_loader():
    manager = SettingsManager(make_settings())
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return {"SIG_CHG_5M_MIN_PCT": 4.0 + calls / 100}

    manager.set_override_loader(loader)
    task = asyncio.create_task(config_hot_reload_loop(manager, interval_sec=0.01))
    try:
        for _ in range(100):
            if calls >= 2:
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls >= 2
    assert manager.current.sig_chg_5m_min_pct >= 4.02
    # sanity: JSON-serializable public config
    json.dumps(manager.current.public_dict(), default=str)
