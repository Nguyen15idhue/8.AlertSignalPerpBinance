from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT_DIR, Settings, SettingsManager
from app.main import create_app
from app.services import digest as digest_module
from app.services.digest import (
    DigestNotification,
    build_digest_content,
    digest_due,
    enqueue_daily_digest,
    format_daily_digest,
    vn_date_str,
    vn_day_start_ms,
)
from app.services.outcomes import OutcomeService
from app.services.settings_store import (
    InvalidSettingsError,
    get_settings_payload,
    update_settings,
)
ENV_EXAMPLE = ROOT_DIR / ".env.example"
T = 1_800_000_000_000 - (1_800_000_000_000 % 60_000)
HOUR_MS = 3_600_000


def make_settings(**overrides):
    base = {"telegram_chat_id": "chat-test"}
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


from app.services.stats import (  # noqa: E402
    SignalStatRow,
    StatsData,
    TradeStatRow,
    breakdown,
    compute_trade_metrics,
    count_statuses,
    label_distribution,
    near_miss_stats,
    summarize_paper,
)


def sig(sid=1, **kw) -> SignalStatRow:
    base = dict(
        id=sid,
        symbol="TESTUSDT",
        trigger_time=T,
        market_cap_usd=50_000_000.0,
        score=70.0,
        vol_ratio_5m=15.0,
        taker_buy_5m=0.72,
        funding_rate=0.0001,
        basis_pct=0.2,
        chg_5m_pct=5.0,
        outcome_status="DONE",
        label="XA",
    )
    base.update(kw)
    return SignalStatRow(**base)


def trade(tid=1, sid=1, **kw) -> TradeStatRow:
    base = dict(
        id=tid,
        signal_id=sid,
        strategy="A_IMMEDIATE",
        status="CLOSED",
        exit_reason="TP",
        opened_at=T,
        closed_at=T + 600_000,
        entry_ref_price=100.0,
        exit_ref_price=95.0,
        pnl_pct_gross=4.8,
        pnl_pct_net=4.7,
        pnl_usd=4.7,
        fees_usd=0.1,
        funding_usd=0.0,
        mfe_pct=5.0,
        mae_pct=1.0,
        notional_usd=100.0,
    )
    base.update(kw)
    return TradeStatRow(**base)


def test_metrics_only_closed_excludes_expired_cancelled():
    trades = [
        trade(1, pnl_pct_net=5.0, pnl_usd=5.0, exit_reason="TP"),
        trade(2, pnl_pct_net=-2.0, pnl_usd=-2.0, exit_reason="SL", closed_at=T + 700_000),
        trade(3, status="EXPIRED", exit_reason=None, pnl_pct_net=None, pnl_usd=None, opened_at=None),
        trade(4, status="CANCELLED", exit_reason=None, pnl_pct_net=None, pnl_usd=None),
        trade(5, status="OPEN", exit_reason=None, pnl_pct_net=None, pnl_usd=None),
    ]
    m = compute_trade_metrics(trades)
    assert m["closed_count"] == 2
    assert m["wins"] == 1 and m["losses"] == 1
    assert m["win_rate_pct"] == pytest.approx(50.0)
    assert m["avg_pnl_pct_net"] == pytest.approx(1.5)
    assert m["median_pnl_pct_net"] == pytest.approx(1.5)
    assert m["profit_factor"] == pytest.approx(2.5)
    assert m["total_pnl_usd"] == pytest.approx(3.0)
    assert m["max_loss_streak"] == 1
    assert m["max_drawdown_usd"] == pytest.approx(2.0)
    assert m["max_drawdown_pct"] == pytest.approx(2.0 / 5.0 * 100.0)
    assert m["exit_reasons"] == {"TP": 1, "SL": 1, "TIME": 0}
    assert m["avg_mfe_pct"] == pytest.approx(5.0)
    assert m["avg_mae_pct"] == pytest.approx(1.0)
    empty = compute_trade_metrics([trades[2]])
    assert empty["closed_count"] == 0 and empty["win_rate_pct"] is None
    assert count_statuses(trades) == {
        "ARMED": 0,
        "OPEN": 1,
        "CLOSED": 2,
        "EXPIRED": 1,
        "CANCELLED": 1,
    }


def test_label_distribution_excludes_incomplete_from_denominator():
    signals = [
        sig(1, outcome_status="DONE", label="XA"),
        sig(2, outcome_status="DONE", label="VUA_LEN_VUA_XA"),
        sig(3, outcome_status="DONE", label="BAY_TIEP"),
        sig(4, outcome_status="INCOMPLETE", label=None),
        sig(5, outcome_status="PENDING", label=None),
    ]
    out = label_distribution(signals)
    assert out["done"] == 3
    assert out["incomplete"] == 1
    assert out["pending"] == 1
    assert out["denominator"] == 3
    assert out["counts"] == {
        "XA": 1,
        "BAY_TIEP": 1,
        "VUA_LEN_VUA_XA": 1,
        "DI_NGANG": 0,
    }
    assert out["rates_pct"]["XA"] == pytest.approx(100.0 / 3)
    assert out["rates_pct"]["DI_NGANG"] == 0.0
    assert out["dump_rate_pct"] == pytest.approx(200.0 / 3)
    # Không có DONE → rate None, không chia 0
    only_inc = label_distribution([sig(1, outcome_status="INCOMPLETE", label=None)])
    assert only_inc["rates_pct"]["XA"] is None
    assert only_inc["dump_rate_pct"] is None


def test_summary_b_fill_rate_expectancy_per_signal_and_skipped():
    settings = make_settings()
    signals = [
        sig(1, score=80, market_cap_usd=5_000_000.0, trigger_time=T + 17 * 3_600_000 + 30 * 60_000),
        sig(2, score=50, market_cap_usd=80_000_000.0, outcome_status="DONE", label="BAY_TIEP"),
        sig(3, score=30, market_cap_usd=None, outcome_status="INCOMPLETE", label=None),
    ]
    trades = [
        trade(1, 1, strategy="A_IMMEDIATE", status="CLOSED", pnl_pct_net=5.0, pnl_usd=5.0),
        trade(2, 2, strategy="A_IMMEDIATE", status="OPEN", exit_reason=None, pnl_pct_net=None, pnl_usd=None),
        trade(3, 1, strategy="B_CONFIRM", status="CLOSED", pnl_pct_net=-2.0, pnl_usd=-2.0, exit_reason="SL"),
        trade(4, 2, strategy="B_CONFIRM", status="EXPIRED", exit_reason=None, pnl_pct_net=None, pnl_usd=None, opened_at=None),
        trade(5, 3, strategy="B_CONFIRM", status="OPEN", exit_reason=None, pnl_pct_net=None, pnl_usd=None),
    ]
    summary = summarize_paper(
        signals,
        trades,
        settings=settings,
        skipped={"A_IMMEDIATE": 1, "B_CONFIRM": 0},
    )
    assert summary["total_signals"] == 3
    a = summary["strategies"]["A_IMMEDIATE"]
    b = summary["strategies"]["B_CONFIRM"]
    assert a["entered"] == 2 and a["fill_rate_pct"] == pytest.approx(200.0 / 3)
    assert a["metrics"]["closed_count"] == 1
    assert b["entered"] == 2  # CLOSED + OPEN; EXPIRED không tính vào fill rate
    assert b["fill_rate_pct"] == pytest.approx(200.0 / 3)
    assert b["status_counts"]["EXPIRED"] == 1
    assert b["metrics"]["closed_count"] == 1  # EXPIRED không vào win rate
    assert b["metrics"]["win_rate_pct"] == 0.0
    assert b["expectancy_per_signal_usd"] == pytest.approx(-2.0 / 3)
    assert summary["skipped"] == {"A_IMMEDIATE": 1, "B_CONFIRM": 0, "total": 1}
    assert a["skipped"] == 1
    out = summary["outcomes"]
    assert out["done"] == 2 and out["incomplete"] == 1
    assert "note" in out
    # Slippage sensitivity: mỗi chiến lược có 3 mức 0.10/0.25/0.50
    assert [r["slippage_pct"] for r in summary["slippage_sensitivity"]["A_IMMEDIATE"]] == [
        0.1,
        0.25,
        0.5,
    ]
    assert summary["slippage_sensitivity"]["A_IMMEDIATE"][0]["trades"] == 1
    # Lọc strategy
    only_b = summarize_paper(signals, trades, settings=settings, strategies_filter=["B_CONFIRM"])
    assert list(only_b["strategies"].keys()) == ["B_CONFIRM"]


def test_breakdown_buckets_hour_vn_mcap_score_vol_taker_funding():
    # 17:30 UTC + 7h = 00:30 VN ngày hôm sau → giờ VN 00:00
    utc_17_30 = (T // (24 * HOUR_MS)) * (24 * HOUR_MS) + 17 * HOUR_MS + 30 * 60_000
    signals = [
        sig(
            1,
            trigger_time=utc_17_30,
            market_cap_usd=5_000_000.0,
            score=25.0,
            vol_ratio_5m=7.0,
            taker_buy_5m=0.60,
            funding_rate=-0.003,
        ),
        sig(
            2,
            trigger_time=utc_17_30 + 3_600_000,
            market_cap_usd=100_000_000.0,
            score=85.0,
            vol_ratio_5m=60.0,
            taker_buy_5m=0.90,
            funding_rate=0.0004,
            outcome_status="DONE",
            label="BAY_TIEP",
        ),
        sig(
            3,
            trigger_time=utc_17_30,
            market_cap_usd=None,
            score=None,
            vol_ratio_5m=None,
            taker_buy_5m=None,
            funding_rate=None,
            outcome_status="INCOMPLETE",
            label=None,
        ),
    ]
    trades = [
        trade(1, 1, strategy="A_IMMEDIATE", pnl_pct_net=4.0, pnl_usd=4.0),
        trade(2, 2, strategy="A_IMMEDIATE", pnl_pct_net=-1.0, pnl_usd=-1.0),
        trade(3, 2, strategy="B_CONFIRM", pnl_pct_net=3.0, pnl_usd=3.0),
    ]
    res = breakdown(signals, trades, ["hour", "mcap", "score", "vol_ratio", "taker", "funding"])
    hours = {r["bucket"]: r for r in res["hour"]}
    assert "00:00" in hours and "01:00" in hours
    assert hours["00:00"]["signals"] == 2
    assert hours["01:00"]["signals"] == 1
    mcap = {r["bucket"]: r for r in res["mcap"]}
    assert mcap["1-10M"]["signals"] == 1
    assert mcap["50-200M"]["signals"] == 1
    assert mcap["unknown"]["signals"] == 1
    assert mcap["1-10M"]["strategies"]["A_IMMEDIATE"]["win_rate_pct"] == pytest.approx(100.0)
    assert mcap["50-200M"]["strategies"]["A_IMMEDIATE"]["total_pnl_usd"] == pytest.approx(-1.0)
    assert mcap["50-200M"]["strategies"]["B_CONFIRM"]["avg_pnl_pct_net"] == pytest.approx(3.0)
    score = {r["bucket"]: r for r in res["score"]}
    assert score["20-40"]["signals"] == 1
    assert score["80-100"]["signals"] == 1
    vol = {r["bucket"]: r for r in res["vol_ratio"]}
    assert vol["5-10x"]["signals"] == 1 and vol[">=50x"]["signals"] == 1
    taker = {r["bucket"]: r for r in res["taker"]}
    assert taker["55-65%"]["signals"] == 1 and taker[">=85%"]["signals"] == 1
    funding = {r["bucket"]: r for r in res["funding"]}
    assert funding["<-0.2%"]["signals"] == 1
    assert funding["0..0.05%"]["signals"] == 1
    # outcomes count only DONE in bucket
    assert hours["00:00"]["outcomes"]["done"] == 1
    assert hours["00:00"]["outcomes"]["incomplete"] == 1
    assert hours["00:00"]["outcomes"]["rates_pct"]["XA"] == pytest.approx(100.0)


def test_near_miss_stats_counts_conditions():
    stats = near_miss_stats(
        [["taker_buy_5m"], ["taker_buy_5m", "vol_ratio_5m"], ["vol_ratio_5m"]]
    )
    assert stats["total"] == 3
    assert stats["by_condition"]["taker_buy_5m"] == 2
    assert stats["by_condition"]["vol_ratio_5m"] == 2


class FakeSettingsRepo:
    def __init__(self):
        self.overrides: dict[str, Any] = {}
        self.updated_at: dict[str, int] = {}

    async def load_overrides(self):
        return dict(self.overrides)

    async def save_overrides(self, updates, *, updated_at):
        for k, v in updates.items():
            self.overrides[k] = v
            self.updated_at[k] = updated_at

    async def get_updated_at(self):
        return dict(self.updated_at)


@pytest.mark.asyncio
async def test_settings_payload_metadata_and_update_validation_hot_reload():
    base = make_settings()
    manager = SettingsManager(base)
    repo = FakeSettingsRepo()
    payload = await get_settings_payload(manager, repo)
    assert "SIG_CHG_5M_MIN_PCT" in payload["editable"]
    meta = payload["editable"]["SIG_CHG_5M_MIN_PCT"]
    assert meta["type"] == "float"
    assert meta["value"] == pytest.approx(4.0)
    assert meta["constraints"].get("gt") == 0
    assert meta["constraints"].get("le") == 100
    assert payload["editable"]["SIG_MAX_ALERTS_PER_HOUR"]["type"] == "int"
    assert payload["editable"]["TG_NOTIFY_PUMP"]["type"] == "bool"
    imm = {x["env_key"]: x["value"] for x in payload["immutable"]}
    assert imm["OUTCOME_HORIZON_MIN"] == 120
    assert imm["PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN"] == 120
    # Không lộ secret trong payload
    text = str(payload)
    assert "change_me_web_password" not in text
    assert "TELEGRAM_BOT_TOKEN" not in payload["editable"]

    result = await update_settings(
        manager,
        repo,
        {"SIG_CHG_5M_MIN_PCT": 5.5, "TG_NOTIFY_PUMP": False},
        now_ms_value=1234,
    )
    assert result["changed"] is True
    assert manager.current.sig_chg_5m_min_pct == pytest.approx(5.5)
    assert manager.current.tg_notify_pump is False
    assert repo.overrides["SIG_CHG_5M_MIN_PCT"] == 5.5
    assert repo.updated_at["SIG_CHG_5M_MIN_PCT"] == 1234
    payload2 = await get_settings_payload(manager, repo)
    assert "SIG_CHG_5M_MIN_PCT" in payload2["overrides"]
    # Lưu thêm key khác giữ override cũ
    await update_settings(manager, repo, {"SIG_TAKER_BUY_5M_MIN": 0.7}, now_ms_value=2345)
    assert manager.current.sig_chg_5m_min_pct == pytest.approx(5.5)
    assert manager.current.sig_taker_buy_5m_min == pytest.approx(0.7)

    # Khóa immutable bị chặn
    with pytest.raises(InvalidSettingsError):
        await update_settings(manager, repo, {"OUTCOME_HORIZON_MIN": 60}, now_ms_value=3000)
    assert manager.current.outcome_horizon_min == 120
    # Khóa lạ bị chặn
    with pytest.raises(InvalidSettingsError):
        await update_settings(manager, repo, {"NOT_A_KEY": 1}, now_ms_value=3000)
    # Giá trị ngoài range bị chặn, giữ nguyên cấu hình cũ
    with pytest.raises(InvalidSettingsError) as exc_info:
        await update_settings(manager, repo, {"SIG_CHG_5M_MIN_PCT": 999}, now_ms_value=3000)
    assert exc_info.value.errors
    assert manager.current.sig_chg_5m_min_pct == pytest.approx(5.5)
    # Cross-field: MCAP_MIN >= MCAP_MAX bị chặn
    with pytest.raises(InvalidSettingsError):
        await update_settings(manager, repo, {"MCAP_MIN_USD": 600_000_000}, now_ms_value=3000)
    # Không rỗng
    with pytest.raises(InvalidSettingsError):
        await update_settings(manager, repo, {}, now_ms_value=3000)


def test_digest_format_no_empty_and_content():
    settings = make_settings()
    signals = [
        sig(1, symbol="<X>&USDT", score=90.0),
        sig(2, symbol="AAAUSDT", score=60.0, label="BAY_TIEP"),
        sig(3, symbol="BBBUSDT", score=10.0, outcome_status="INCOMPLETE", label=None),
    ]
    trades = [
        trade(1, 1, strategy="A_IMMEDIATE", pnl_pct_net=4.0, pnl_usd=4.0),
        trade(2, 2, strategy="B_CONFIRM", pnl_pct_net=-1.0, pnl_usd=-1.0),
    ]
    # Chọn now = 07:06 VN ngày 02/01/2026
    # 2026-01-02 00:06 UTC = 07:06 VN
    from datetime import datetime, timezone

    now = int(datetime(2026, 1, 2, 0, 6, tzinfo=timezone.utc).timestamp() * 1000)
    content = build_digest_content(
        signals, trades, {"A_IMMEDIATE": 1, "B_CONFIRM": 0}, [["taker_buy_5m"]], settings,
        now_ms_value=now,
    )
    assert content is not None
    assert content["dedupe_key"] == "DAILY:2026-01-02"
    assert content["date"] == "2026-01-01"
    text = content["text"]
    assert "&lt;X&gt;&amp;USDT" in text
    assert "<X>" not in text
    assert "TỔNG HỢP NGÀY 2026-01-01" in text
    assert "Tín hiệu: <b>3</b>" in text
    assert "INCOMPLETE: 1" in text
    assert "A_IMMEDIATE" in text and "B_CONFIRM" in text
    assert "Top 3 coin" in text
    assert "Bỏ qua do chạm cap" in text
    assert len(text) <= 4096
    assert build_digest_content([], trades, {}, [], settings, now_ms_value=now) is None
    with pytest.raises(ValueError):
        format_daily_digest("2026-01-01", {"total_signals": 0}, [])
    assert vn_date_str(now) == "2026-01-02"
    assert vn_day_start_ms(now) == int(
        datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc).timestamp() * 1000
    )
    assert digest_due(now, "07:05") is True
    assert digest_due(now - 60_000, "07:05") is True
    assert digest_due(now - 120_000, "07:05") is False


class FakeDigestRepo:
    def __init__(self):
        self.rows: dict[str, DigestNotification] = {}

    async def exists(self, dedupe_key):
        return dedupe_key in self.rows

    async def create(self, row: DigestNotification):
        if row.dedupe_key in self.rows:
            return None
        self.rows[row.dedupe_key] = row
        return len(self.rows)


@pytest.mark.asyncio
async def test_enqueue_daily_digest_dedupe_toggle_and_no_empty(monkeypatch):
    from datetime import datetime, timezone

    now = int(datetime(2026, 1, 2, 0, 6, tzinfo=timezone.utc).timestamp() * 1000)
    settings = make_settings(tg_daily_digest=True)
    data = StatsData(
        [sig(1, symbol="AAAUSDT")],
        [trade(1, 1)],
        {},
        [],
    )

    async def fake_load(session_factory, **kwargs):
        return data

    monkeypatch.setattr(digest_module, "load_stats_data", fake_load)
    repo = FakeDigestRepo()
    res = await enqueue_daily_digest(
        None, lambda: settings, repository=repo, now_ms_value=now
    )
    assert res is not None and res["dedupe_key"] == "DAILY:2026-01-02"
    assert "DAILY:2026-01-02" in repo.rows
    # Lần 2 không gửi trùng
    assert await enqueue_daily_digest(
        None, lambda: settings, repository=repo, now_ms_value=now + 1000
    ) is None
    # Tắt toggle → không gửi
    off = make_settings(tg_daily_digest=False)
    repo2 = FakeDigestRepo()
    assert await enqueue_daily_digest(
        None, lambda: off, repository=repo2, now_ms_value=now
    ) is None
    # 0 signal → không gửi tin rỗng
    async def fake_empty(session_factory, **kwargs):
        return StatsData([], [], {}, [])

    monkeypatch.setattr(digest_module, "load_stats_data", fake_empty)
    repo3 = FakeDigestRepo()
    assert await enqueue_daily_digest(
        None, lambda: settings, repository=repo3, now_ms_value=now
    ) is None


class FakeOutcomeRepo:
    def __init__(self):
        self.done = [
            SimpleNamespace(id=1, symbol="A", trigger_time=T, trigger_price=100.0, leg_start_at=None, outcome_status="DONE"),
        ]
        self.metrics = {
            1: {"peak_pct": 6.0, "max_dd_from_peak_pct": -6.0, "trough_vs_trigger_pct": -3.0, "label": "BAY_TIEP"}
        }
        self.updated_labels: dict[int, str] = {}

    async def list_pending_signals(self):
        return []

    async def get_window_bars(self, symbol, trigger_time):
        return []

    async def update_outcome(self, signal_id, result):
        pass

    async def list_done_signals(self):
        return self.done

    async def update_label(self, signal_id, label):
        self.updated_labels[signal_id] = label

    async def get_outcome_metrics(self, signal_id):
        return self.metrics.get(signal_id)


@pytest.mark.asyncio
async def test_recompute_labels_only_done():
    repo = FakeOutcomeRepo()
    settings = make_settings()
    service = OutcomeService(lambda: settings, repo)
    changed = await service.recompute_labels()
    assert changed == 1
    assert repo.updated_labels[1] == "VUA_LEN_VUA_XA"


def _auth():
    token = base64.b64encode(b"admin:change_me_web_password").decode()
    return {"Authorization": f"Basic {token}"}


class FakeDB:
    async def ping(self):
        return True

    async def count_pending_notifications(self):
        return 0

    async def close(self):
        pass


class FakeConn:
    async def check_all(self):
        return {}

    def health_summary(self):
        return {"status": "ok"}


def test_p3c_pages_and_settings_api_routes():
    app = create_app(
        settings=make_settings(),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    with TestClient(app) as client:
        for path in ("/paper", "/stats", "/settings"):
            assert client.get(path).status_code == 401
            assert client.get(path, headers=_auth()).status_code == 200
        res = client.get("/api/settings", headers=_auth())
        assert res.status_code == 200
        body = res.json()
        assert "editable" in body and "OUTCOME_HORIZON_MIN" in {
            x["env_key"] for x in body["immutable"]
        }
        assert "OUTCOME_HORIZON_MIN" not in body["editable"]
        # FakeDB không có session_factory → PUT trả 503 (cần CSRF header)
        csrf = {**_auth(), "X-Radar-Request": "web"}
        assert client.put("/api/settings", headers=_auth(), json={"SIG_MAX_ALERTS_PER_HOUR": 10}).status_code == 403
        assert client.put("/api/settings", headers=csrf, json={"SIG_MAX_ALERTS_PER_HOUR": 10}).status_code == 503
        # Recomputed labels cần DB → 503
        assert client.post("/api/outcomes/recompute-labels", headers=csrf).status_code == 503
        # API paper / stats rỗng với DB không session
        assert client.get("/api/paper", headers=_auth()).json()["total"] == 0
        assert client.get("/api/paper/summary", headers=_auth()).status_code == 200
        assert client.get("/api/stats/breakdown?dim=hour", headers=_auth()).status_code == 200
        assert client.get("/api/stats/breakdown?dim=bad", headers=_auth()).status_code == 422
        assert client.get("/api/stats/near-misses", headers=_auth()).status_code == 200
