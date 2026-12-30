from __future__ import annotations

from typing import Any

import pytest

from app.config import ROOT_DIR, Settings
from app.services.paper import (
    BAR_MS,
    HOUR_MS,
    STRATEGY_A,
    STRATEGY_B,
    Bar,
    FundingQuote,
    PaperEngine,
    PaperNotification,
    PaperTradeState,
    SignalForPaper,
    cancel_trade,
    compute_funding,
    compute_slippage_sensitivity,
    create_a_trade,
    create_b_trade,
    expire_armed_if_due,
    generate_settlement_times,
    process_b_bar,
    process_open_bar,
    taker_buy_3m_at,
    trade_state_from_orm,
)
from app.services.telegram import format_dump_confirm_message

ENV_EXAMPLE = ROOT_DIR / ".env.example"
T = 1_800_000_000_000 - (1_800_000_000_000 % 60_000)


def make_settings(**overrides):
    base = {"telegram_chat_id": "chat-test"}
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


def mkbar(
    open_time: int,
    *,
    open_p: float = 100.0,
    high: float = 100.0,
    low: float = 100.0,
    close: float = 100.0,
    qv: float = 1000.0,
    tb: float = 500.0,
    taker3: float | None = None,
) -> Bar:
    return Bar(
        open_time=open_time,
        open=open_p,
        high=high,
        low=low,
        close=close,
        quote_volume=qv,
        taker_buy_quote=tb,
        taker_buy_3m=taker3,
    )


def a_trade(settings=None, **kw) -> PaperTradeState:
    settings = settings or make_settings()
    return create_a_trade(
        signal_id=kw.get("signal_id", 1),
        symbol="TESTUSDT",
        trigger_time=kw.get("trigger_time", T),
        trigger_price=kw.get("trigger_price", 100.0),
        high_t=kw.get("high_t", 101.0),
        high_5m=kw.get("high_5m", 102.0),
        settings=settings,
    )


def test_a_entry_exit_effective_pnl_no_double_slippage():
    settings = make_settings()
    state = a_trade(settings)
    assert state.status == "OPEN"
    assert state.opened_at == T
    assert state.entry_ref_price == 100.0
    assert state.entry_price == pytest.approx(99.9)
    assert state.stop_price == pytest.approx(102.0 * 1.01)
    assert state.tp_price == pytest.approx(99.9 * 0.95)
    assert state.expires_at == T + 60 * BAR_MS

    # Nến t+1 không chạm stop/TP
    s = process_open_bar(
        state,
        mkbar(T, open_p=99.5, high=100.5, low=98.5, close=99.0),
        settings=settings,
    )
    assert s.status == "OPEN"
    # Nến cuối t+60 close 95 → TIME tại close
    s = process_open_bar(
        s,
        mkbar(T + 59 * BAR_MS, open_p=96.0, high=97.0, low=95.0, close=95.0),
        settings=settings,
    )
    assert s.status == "CLOSED"
    assert s.exit_reason == "TIME"
    assert s.closed_at == T + 60 * BAR_MS
    assert s.exit_ref_price == 95.0
    assert s.exit_price == pytest.approx(95.0 * 1.001)

    entry_price = 99.9
    exit_price = 95.0 * 1.001
    fees = 100.0 * 0.0005 * (1.0 + exit_price / entry_price)
    gross = (entry_price - exit_price) / entry_price * 100.0
    fee_pct = fees / 100.0 * 100.0
    expected_net = gross - fee_pct
    assert s.fees_usd == pytest.approx(fees)
    assert s.pnl_pct_gross == pytest.approx(gross)
    assert s.pnl_pct_net == pytest.approx(expected_net)
    assert s.pnl_usd == pytest.approx(expected_net)
    # Không trừ slippage lần 2: net phải cao hơn gross - fee - 0.2%
    assert s.pnl_pct_net > gross - fee_pct - 0.15
    # slippage_usd chỉ audit, đã nằm trong giá hiệu dụng
    qty = 100.0 / entry_price
    assert s.slippage_usd == pytest.approx(
        qty * (100.0 - entry_price) + qty * (exit_price - 95.0)
    )


def test_exit_order_gap_sl_tp_both_hit():
    settings = make_settings()
    base = a_trade(settings)
    stop = base.stop_price
    tp = base.tp_price
    assert stop is not None and tp is not None

    # Cùng nến chạm cả SL và TP → SL trước tại stop
    s = process_open_bar(
        base,
        mkbar(T, open_p=100.0, high=stop + 1.0, low=tp - 1.0, close=100.0),
        settings=settings,
    )
    assert s.exit_reason == "SL"
    assert s.exit_ref_price == pytest.approx(stop)

    # Gap open trên stop → khớp tại open
    s2 = process_open_bar(
        base,
        mkbar(T, open_p=stop + 2.0, high=stop + 3.0, low=99.0, close=100.0),
        settings=settings,
    )
    assert s2.exit_reason == "SL"
    assert s2.exit_ref_price == pytest.approx(stop + 2.0)

    # Gap open dưới TP → khớp tại open
    s3 = process_open_bar(
        base,
        mkbar(T, open_p=tp - 2.0, high=99.0, low=tp - 3.0, close=99.0),
        settings=settings,
    )
    assert s3.exit_reason == "TP"
    assert s3.exit_ref_price == pytest.approx(tp - 2.0)

    # Chỉ chạm TP trong nến
    s4 = process_open_bar(
        base,
        mkbar(T, open_p=100.0, high=101.0, low=tp - 0.1, close=99.0),
        settings=settings,
    )
    assert s4.exit_reason == "TP"
    assert s4.exit_ref_price == pytest.approx(tp)
    assert s4.exit_price == pytest.approx(tp * 1.001)

    # Chỉ chạm SL trong nến
    s5 = process_open_bar(
        base,
        mkbar(T, open_p=100.0, high=stop + 0.01, low=99.0, close=99.5),
        settings=settings,
    )
    assert s5.exit_reason == "SL"
    assert s5.exit_ref_price == pytest.approx(stop)


def test_a_timeout_t_plus_60_and_ignores_after_expiry():
    settings = make_settings()
    state = a_trade(settings)
    for i in range(1, 60):
        state = process_open_bar(
            state,
            mkbar(T + (i - 1) * BAR_MS, open_p=99.0, high=100.0, low=98.0, close=99.0),
            settings=settings,
        )
        assert state.status == "OPEN"
    assert state.last_processed_bar == T + 58 * BAR_MS
    closed = process_open_bar(
        state,
        mkbar(T + 59 * BAR_MS, open_p=99.0, high=100.0, low=98.0, close=98.5),
        settings=settings,
    )
    assert closed.status == "CLOSED"
    assert closed.exit_reason == "TIME"
    assert closed.exit_ref_price == 98.5
    assert closed.closed_at == T + 60 * BAR_MS
    # Nến sau expiry bị bỏ qua
    after = mkbar(T + 60 * BAR_MS, open_p=50.0, high=120.0, low=40.0, close=60.0)
    assert process_open_bar(state, after, settings=settings) is state
    assert process_open_bar(closed, after, settings=settings) is closed


def b_state(settings=None, high_t=100.0) -> PaperTradeState:
    return create_b_trade(
        signal_id=2,
        symbol="TESTUSDT",
        trigger_time=T,
        trigger_price=100.0,
        high_t=high_t,
        settings=settings or make_settings(),
    )


def test_b_arm_peak_ref_and_no_lookahead_future_high():
    settings = make_settings()
    state = b_state(settings, high_t=100.0)
    assert state.status == "ARMED"
    assert state.armed_until == T + 90 * BAR_MS
    assert state.peak_ref_price == 100.0
    assert state.opened_at is None

    # Nến t+1 high 104; không xác nhận (close 103 → drawdown -0.96%)
    s = process_b_bar(
        state,
        mkbar(T, open_p=101.0, high=104.0, low=100.5, close=103.0),
        taker_buy_3m=0.6,
        now_ms_value=T + BAR_MS,
        settings=settings,
    )
    assert s.status == "ARMED"
    assert s.peak_ref_price == 104.0
    assert s.last_processed_bar == T
    # Nến tương lai high 200 không được dùng khi xác nhận ở t+2
    # close t+2 = 101.5 → drawdown 101.5/104-1 = -2.40%
    s2 = process_b_bar(
        s,
        mkbar(T + BAR_MS, open_p=103.0, high=105.0, low=101.0, close=101.5),
        taker_buy_3m=0.44,
        now_ms_value=T + 2 * BAR_MS,
        settings=settings,
    )
    assert s2.status == "OPEN"
    assert s2.peak_ref_price == 105.0  # high nến xác nhận được cập nhật trước khi xác nhận
    assert s2.entry_ref_price == 101.5
    assert s2.stop_price == pytest.approx(105.0 * 1.005)
    # taker 3m quá cao thì không xác nhận
    s_high_taker = process_b_bar(
        s,
        mkbar(T + BAR_MS, open_p=103.0, high=105.0, low=101.0, close=101.5),
        taker_buy_3m=0.46,
        now_ms_value=T + 2 * BAR_MS,
        settings=settings,
    )
    assert s_high_taker.status == "ARMED"
    # drawdown chưa đủ -2% thì không xác nhận
    s_no_dd = process_b_bar(
        s,
        mkbar(T + BAR_MS, open_p=104.0, high=105.0, low=103.0, close=103.5),
        taker_buy_3m=0.30,
        now_ms_value=T + 2 * BAR_MS,
        settings=settings,
    )
    assert s_no_dd.status == "ARMED"


def test_b_confirm_at_minute_80_hard_timeout_trigger_plus_120():
    settings = make_settings()
    state = b_state(settings, high_t=100.0)
    # Bars t+1..t+79 cập nhật peak lên 104; không confirm
    s = state
    for i in range(1, 80):
        open_time = T + (i - 1) * BAR_MS
        s = process_b_bar(
            s,
            mkbar(open_time, open_p=103.0, high=104.0, low=102.0, close=103.5),
            taker_buy_3m=0.6,
            now_ms_value=open_time + BAR_MS,
            settings=settings,
        )
    assert s.status == "ARMED" and s.peak_ref_price == 104.0

    # Nến thứ 80 sau trigger: open_time = T + 79*60s, close_time = T + 80*60s
    confirm_bar = mkbar(
        T + 79 * BAR_MS, open_p=103.0, high=103.2, low=100.8, close=101.0
    )
    s = process_b_bar(
        s,
        confirm_bar,
        taker_buy_3m=0.40,
        now_ms_value=T + 80 * BAR_MS,
        settings=settings,
    )
    assert s.status == "OPEN"
    assert s.confirmed_at == T + 80 * BAR_MS
    assert s.opened_at == T + 80 * BAR_MS
    assert s.entry_ref_price == 101.0
    assert s.entry_price == pytest.approx(101.0 * 0.999)
    assert s.stop_price == pytest.approx(104.0 * 1.005)
    assert s.tp_price == pytest.approx(101.0 * 0.999 * 0.95)
    assert s.expires_at == T + 120 * BAR_MS  # hard timeout, không phải +140'

    # Giữ tới nến cuối trigger+120 (open_time = T + 119*60s) → TIME tại close
    for i in range(81, 120):
        open_time = T + (i - 1) * BAR_MS
        s = process_open_bar(
            s,
            mkbar(open_time, open_p=101.0, high=102.0, low=100.0, close=100.5),
            settings=settings,
        )
        assert s.status == "OPEN"
    closed = process_open_bar(
        s,
        mkbar(T + 119 * BAR_MS, open_p=100.5, high=101.0, low=99.5, close=99.0),
        settings=settings,
    )
    assert closed.status == "CLOSED"
    assert closed.exit_reason == "TIME"
    assert closed.closed_at == T + 120 * BAR_MS
    assert closed.exit_ref_price == 99.0


def test_b_expired_after_90_and_missed_data_no_retro_entry():
    settings = make_settings()
    state = b_state(settings)
    # Không có nến nào, now = armed_until → EXPIRED NO_CONFIRM
    expired = expire_armed_if_due(state, now_ms_value=T + 90 * BAR_MS)
    assert expired.status == "EXPIRED"
    assert expired.meta["expired_reason"] == "NO_CONFIRM"
    assert expired.opened_at is None and expired.pnl_usd is None

    # Nến cuối cửa sổ arm không confirm → EXPIRED NO_CONFIRM
    s = state
    for i in range(1, 91):
        open_time = T + (i - 1) * BAR_MS
        s = process_b_bar(
            s,
            mkbar(open_time, open_p=100.0, high=100.5, low=99.5, close=100.0),
            taker_buy_3m=0.6,
            now_ms_value=open_time + BAR_MS,
            settings=settings,
        )
    assert s.status == "EXPIRED"
    assert s.meta["expired_reason"] == "NO_CONFIRM"
    assert s.opened_at is None

    # Nến xác nhận bị lỡ quá 30s → EXPIRED MISSED_DATA, không retro-entry
    confirm_bar = mkbar(T, open_p=100.0, high=100.5, low=97.0, close=98.0)
    missed = process_b_bar(
        state,
        confirm_bar,
        taker_buy_3m=0.30,
        now_ms_value=T + BAR_MS + 31_000,
        settings=settings,
    )
    assert missed.status == "EXPIRED"
    assert missed.meta["expired_reason"] == "MISSED_DATA"
    assert missed.opened_at is None
    assert missed.entry_price is None
    # Lag đúng 30s vẫn cho vào
    on_time = process_b_bar(
        state,
        confirm_bar,
        taker_buy_3m=0.30,
        now_ms_value=T + BAR_MS + 30_000,
        settings=settings,
    )
    assert on_time.status == "OPEN"
    # Không dùng nến sau 90' để xác nhận
    beyond = process_b_bar(
        on_time,
        mkbar(T + 90 * BAR_MS, open_p=90.0, high=91.0, low=80.0, close=85.0),
        taker_buy_3m=0.1,
        now_ms_value=T + 91 * BAR_MS,
        settings=settings,
    )
    assert beyond.status == "OPEN"


def test_b_optional_risk_filter_expires_instead_of_open():
    settings = make_settings(paper_b_filter_risk=True)
    state = b_state(settings)
    res = process_b_bar(
        state,
        mkbar(T, open_p=100.0, high=100.5, low=97.0, close=98.0),
        taker_buy_3m=0.30,
        now_ms_value=T + BAR_MS,
        settings=settings,
        funding_rate=-0.003,
        basis_pct=-1.0,
    )
    assert res.status == "EXPIRED"
    assert res.meta["expired_reason"] == "RISK_FILTER"
    assert res.opened_at is None
    # Mặc định tắt filter → vẫn mở B
    normal = process_b_bar(
        b_state(make_settings()),
        mkbar(T, open_p=100.0, high=100.5, low=97.0, close=98.0),
        taker_buy_3m=0.30,
        now_ms_value=T + BAR_MS,
        settings=make_settings(),
        funding_rate=-0.003,
        basis_pct=-1.0,
    )
    assert normal.status == "OPEN"


def test_funding_schedule_1h_4h_8h_T_and_brackets():
    anchor = T + 12 * HOUR_MS  # coi như 12:00 UTC
    # 8h: settlement 12:00 nằm trong (11:00, 13:00]
    assert generate_settlement_times(
        anchor - HOUR_MS, anchor + HOUR_MS, anchor, 8
    ) == [anchor]
    # opened đúng mốc settlement → loại opened, closed đúng mốc → gồm closed
    assert generate_settlement_times(anchor, anchor + 8 * HOUR_MS, anchor, 8) == [
        anchor + 8 * HOUR_MS
    ]
    # 4h: 12,16,20 trong (11:00, 21:00]
    assert generate_settlement_times(
        anchor - HOUR_MS, anchor + 9 * HOUR_MS, anchor, 4
    ) == [anchor, anchor + 4 * HOUR_MS, anchor + 8 * HOUR_MS]
    # 1h: 12,13,14 trong (11:30, 14:00]
    assert generate_settlement_times(
        anchor - 30 * 60_000, anchor + 2 * HOUR_MS, anchor, 1
    ) == [anchor, anchor + HOUR_MS, anchor + 2 * HOUR_MS]
    # T hiện tại là mốc tương lai (16:00) nhưng cần settlement quá khứ (12:00, k=-1)
    future_anchor = anchor + 4 * HOUR_MS
    assert generate_settlement_times(
        anchor - HOUR_MS, anchor + HOUR_MS, future_anchor, 4
    ) == [anchor]
    # Không có T → fallback 8h chuẩn Binance (mốc epoch)
    base8 = (T // (8 * HOUR_MS)) * (8 * HOUR_MS)
    times = generate_settlement_times(base8 - 1, base8 + 8 * HOUR_MS + 1, None, 8)
    assert times == [base8, base8 + 8 * HOUR_MS]
    # interval 1h/4h/8h khác nhau cho cùng cửa sổ 24h
    assert len(generate_settlement_times(anchor, anchor + 24 * HOUR_MS, anchor + HOUR_MS, 1)) == 24
    assert len(generate_settlement_times(anchor, anchor + 24 * HOUR_MS, anchor + HOUR_MS, 4)) == 6
    assert len(generate_settlement_times(anchor, anchor + 24 * HOUR_MS, anchor + HOUR_MS, 8)) == 3


def test_funding_sign_and_quotes():
    t_f = T + HOUR_MS
    # rate dương → short nhận (+)
    total, events = compute_funding(
        1.0,
        [t_f],
        [FundingQuote(t_f - 5000, 100.0, 0.0001), FundingQuote(t_f + 1000, 999.0, 0.5)],
    )
    assert total == pytest.approx(0.01)
    assert len(events) == 1 and events[0]["usd"] == pytest.approx(0.01)
    assert events[0]["quote_ts_ms"] == t_f - 5000
    # rate âm → short trả (−)
    total_neg, _ = compute_funding(
        1.0, [t_f], [FundingQuote(t_f - 5000, 100.0, -0.0002)]
    )
    assert total_neg == pytest.approx(-0.02)
    # Nhiều settlement cộng dồn; quote cuối ≤ t_f được tái sử dụng cho mốc sau
    total2, events2 = compute_funding(
        2.0,
        [t_f, t_f + HOUR_MS, t_f + 2 * HOUR_MS],
        [FundingQuote(t_f - 1, 50.0, 0.001), FundingQuote(t_f + HOUR_MS, 60.0, -0.002)],
    )
    assert total2 == pytest.approx(
        2 * 50 * 0.001 + 2 * 60 * -0.002 + 2 * 60 * -0.002
    )
    assert len(events2) == 3
    # Thiếu quote ≤ t_f → vẫn ghi event missing=True (không im lặng bỏ qua)
    total3, events3 = compute_funding(
        1.0, [t_f], [FundingQuote(t_f + 1000, 100.0, 0.001)]
    )
    assert total3 == 0.0
    assert len(events3) == 1 and events3[0]["missing"] is True
    assert events3[0]["time_ms"] == t_f


def test_close_with_funding_affects_net_pnl_signed():
    settings = make_settings()
    state = a_trade(settings)
    # close tại T+60' TIME close 95
    expiry_bar = mkbar(T + 59 * BAR_MS, open_p=96.0, high=97.0, low=95.0, close=95.0)
    quotes = [FundingQuote(T + 30 * BAR_MS - 1000, 100.0, 0.001)]
    closed = process_open_bar(
        state,
        expiry_bar,
        settings=settings,
        funding_quotes=quotes,
        next_funding_ms=T + 30 * BAR_MS,
        funding_interval_hours=1,
    )
    qty = 100.0 / state.entry_price
    expected_funding = qty * 100.0 * 0.001
    assert closed.funding_usd == pytest.approx(expected_funding)
    assert closed.funding_events[0]["time_ms"] == T + 30 * BAR_MS
    funding_pct = expected_funding / 100.0 * 100.0
    assert closed.pnl_pct_net == pytest.approx(
        closed.pnl_pct_gross - closed.fees_usd / 100.0 * 100.0 + funding_pct
    )
    # rate âm → giảm net
    neg_quotes = [FundingQuote(T + 30 * BAR_MS - 1000, 100.0, -0.001)]
    closed_neg = process_open_bar(
        state,
        expiry_bar,
        settings=settings,
        funding_quotes=neg_quotes,
        next_funding_ms=T + 30 * BAR_MS,
        funding_interval_hours=1,
    )
    assert closed_neg.funding_usd == pytest.approx(-expected_funding)
    assert closed_neg.pnl_pct_net < closed.pnl_pct_net


def test_slippage_sensitivity_recomputed_from_refs():
    settings = make_settings()
    state = a_trade(settings)
    closed = process_open_bar(
        state,
        mkbar(T + 59 * BAR_MS, open_p=96.0, high=97.0, low=95.0, close=95.0),
        settings=settings,
    )
    rows = compute_slippage_sensitivity(closed, settings=settings)
    assert [r["slippage_rate"] for r in rows] == [0.0010, 0.0025, 0.0050]
    assert all(r["approximate"] is True for r in rows)
    # Dòng 0.10% khớp kết quả chính (không funding)
    assert rows[0]["pnl_pct_net"] == pytest.approx(closed.pnl_pct_net)
    r25 = rows[1]
    entry = 100.0 * (1 - 0.0025)
    exit_p = 95.0 * (1 + 0.0025)
    fees = 100.0 * 0.0005 * (1 + exit_p / entry)
    net = (entry - exit_p) / entry * 100.0 - fees / 100.0 * 100.0
    assert r25["entry_price"] == pytest.approx(entry)
    assert r25["exit_price"] == pytest.approx(exit_p)
    assert r25["pnl_pct_net"] == pytest.approx(net)
    assert r25["pnl_usd"] == pytest.approx(net)
    # Slip cao hơn → net thấp hơn
    assert rows[2]["pnl_pct_net"] < rows[1]["pnl_pct_net"] < rows[0]["pnl_pct_net"]
    # Trade chưa đóng → rỗng
    assert compute_slippage_sensitivity(state, settings=settings) == []


def test_mfe_mae_clamp_nonnegative():
    settings = make_settings()
    state = a_trade(settings)
    # Nến giá đứng yên tại entry_price hiệu dụng 99.9 → MFE=0, MAE=0 (clamp ≥0)
    s = process_open_bar(
        state,
        mkbar(T, open_p=99.9, high=99.9, low=99.9, close=99.9),
        settings=settings,
    )
    assert s.mfe_pct == 0.0
    assert s.mae_pct == 0.0
    # high 101 > entry 99.9 → MAE dương; low 95 → MFE dương
    s2 = process_open_bar(
        s,
        mkbar(T + BAR_MS, open_p=99.5, high=101.0, low=95.0, close=98.0),
        settings=settings,
    )
    entry = s.entry_price
    assert s2.mae_pct == pytest.approx((101.0 - entry) / entry * 100.0)
    assert s2.mfe_pct == pytest.approx((entry - 95.0) / entry * 100.0)
    assert s2.mfe_pct >= 0 and s2.mae_pct >= 0


def test_missing_funding_quote_is_marked_incomplete():
    settings = make_settings()
    state = a_trade(settings)
    closed = process_open_bar(
        state,
        mkbar(T + 59 * BAR_MS, open_p=96.0, high=97.0, low=95.0, close=95.0),
        settings=settings,
        funding_quotes=[],
        next_funding_ms=T + 30 * BAR_MS,
        funding_interval_hours=1,
    )
    assert closed.funding_usd == 0.0
    assert closed.funding_events and closed.funding_events[0]["missing"] is True
    assert closed.meta["funding_incomplete"] is True
    assert closed.meta["missing_funding_times"] == [T + 30 * BAR_MS]


@pytest.mark.asyncio
async def test_funding_quotes_persist_and_reload_after_restart():
    settings = make_settings()
    base8 = (T // (8 * HOUR_MS)) * (8 * HOUR_MS)
    opened = base8 - 5 * BAR_MS
    signal = SignalForPaper(
        id=42, symbol="TESTUSDT", trigger_time=opened, trigger_price=100.0
    )
    repo = FakePaperRepo([])
    a = create_a_trade(
        signal_id=42, symbol="TESTUSDT", trigger_time=opened, trigger_price=100.0,
        high_t=101.0, high_5m=102.0, settings=settings,
    )
    a.id = await repo.save_trade(a)
    # Quote đã được lưu DB trước restart, đúng trước settlement base8
    repo.funding_quotes["TESTUSDT"] = [
        FundingQuote(time_ms=base8 - 1000, mark_price=100.0, funding_rate=0.001)
    ]
    # Bars sau opened: t+1..t+60, nến t+60 (close_time=opened+60m) TIME
    bars = []
    for k in range(1, 61):
        bars.append(
            mkbar(opened + (k - 1) * BAR_MS, open_p=100, high=100.2, low=99.8, close=99.9)
        )
    repo.add_bars("TESTUSDT", bars)
    # Engine mới khởi động lại (không có state quote trong RAM, không mark_store)
    engine = PaperEngine(lambda: settings, repo)
    now = opened + 60 * BAR_MS + 1000
    await engine.process_open_trades(now_ms_value=now)
    closed = repo.trades[a.id]
    assert closed.status == "CLOSED"
    assert closed.funding_usd == pytest.approx(
        (100.0 / closed.entry_price) * 100.0 * 0.001
    )
    assert closed.funding_events[0]["time_ms"] == base8
    assert closed.meta.get("funding_incomplete") is None


def test_taker_buy_3m_helper():
    bars = [
        mkbar(T - 2 * BAR_MS, qv=1000.0, tb=500.0),
        mkbar(T - BAR_MS, qv=1000.0, tb=500.0),
        mkbar(T, qv=1000.0, tb=400.0),
    ]
    assert taker_buy_3m_at(bars, 2) == pytest.approx((500 + 500 + 400) / 3000.0)
    assert taker_buy_3m_at(bars, 1) is None
    bars[2] = mkbar(T, qv=1000.0, tb=400.0, taker3=0.44)
    assert taker_buy_3m_at(bars, 2) == 0.44


def test_cancel_trade_and_dump_confirm_format():
    settings = make_settings()
    a = a_trade(settings)
    c = cancel_trade(a, reason="DELISTED", now_ms_value=T + 1000)
    assert c.status == "CANCELLED"
    assert c.meta["cancel_reason"] == "DELISTED"
    assert c.pnl_usd is None
    b = b_state(settings)
    e = cancel_trade(b, reason="DELISTED", now_ms_value=T + 1000)
    assert e.status == "EXPIRED" and e.meta["expired_reason"] == "DELISTED"
    msg = format_dump_confirm_message(
        "<X>&USDT",
        signal_id=5,
        entry_ref_price=98.0,
        peak_ref_price=104.0,
        drawdown_pct=-5.77,
        taker_buy_3m=0.4,
    )
    assert "&lt;X&gt;&amp;USDT" in msg
    assert "DUMP CONFIRM #5" in msg
    assert "<X>" not in msg
    with pytest.raises(ValueError):
        format_dump_confirm_message("", entry_ref_price=1, peak_ref_price=1, drawdown_pct=0, taker_buy_3m=None)


class FakePaperRepo:
    def __init__(self, signals: list[SignalForPaper] | None = None):
        self.signals = list(signals or [])
        self.trades: dict[int, PaperTradeState] = {}
        self.skips: dict[tuple[int, str], str] = {}
        self.notifications: list[PaperNotification] = []
        self.bars: dict[str, list[dict[str, Any]]] = {}
        self.highs: dict[tuple[str, int], tuple[float, float]] = {}
        self.delisted: set[str] = set()
        self.funding_quotes: dict[str, list[FundingQuote]] = {}
        self._next_id = 1

    async def save_funding_quotes(self, rows):
        for symbol, ts_ms, mark, rate in rows:
            quotes = self.funding_quotes.setdefault(symbol, [])
            if not any(q.time_ms == ts_ms for q in quotes):
                quotes.append(
                    FundingQuote(time_ms=ts_ms, mark_price=mark, funding_rate=rate)
                )
        return len(rows)

    async def get_funding_quotes(self, symbol, from_ms, to_ms):
        return sorted(
            [
                q
                for q in self.funding_quotes.get(symbol, [])
                if from_ms <= q.time_ms <= to_ms
            ],
            key=lambda q: q.time_ms,
        )

    def add_bars(self, symbol: str, bars: list[Bar]) -> None:
        self.bars[symbol] = [
            {
                "open_time": b.open_time,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "quote_volume": b.quote_volume,
                "taker_buy_quote": b.taker_buy_quote,
                "taker_buy_3m": b.taker_buy_3m,
            }
            for b in bars
        ]

    async def list_signals_missing_trades(self, limit: int = 200):
        out = []
        for sig in self.signals:
            missing = False
            for strategy in (STRATEGY_A, STRATEGY_B):
                has_trade = any(
                    t.signal_id == sig.id and t.strategy == strategy
                    for t in self.trades.values()
                )
                has_skip = (sig.id, strategy) in self.skips
                if not has_trade and not has_skip:
                    missing = True
                    break
            if missing:
                out.append(sig)
        return out[:limit]

    async def has_trade(self, signal_id: int, strategy: str) -> bool:
        return any(
            t.signal_id == signal_id and t.strategy == strategy
            for t in self.trades.values()
        )

    async def has_skip(self, signal_id: int, strategy: str) -> bool:
        return (signal_id, strategy) in self.skips

    async def get_signal_highs(self, symbol: str, trigger_time: int):
        from app.services.paper import SignalHighs

        val = self.highs.get((symbol, trigger_time))
        return SignalHighs(high_t=val[0], high_5m=val[1]) if val else None

    async def count_open_strategy(self, strategy: str) -> int:
        return sum(
            1
            for t in self.trades.values()
            if t.strategy == strategy and t.status in ("ARMED", "OPEN")
        )

    async def save_skip(self, signal_id: int, strategy: str, reason: str, created_at: int) -> bool:
        key = (signal_id, strategy)
        if key in self.skips:
            return False
        self.skips[key] = reason
        return True

    async def save_trade(self, state: PaperTradeState) -> int | None:
        if any(
            t.signal_id == state.signal_id and t.strategy == state.strategy
            for t in self.trades.values()
        ):
            return None
        state.id = self._next_id
        self._next_id += 1
        self.trades[state.id] = state
        return state.id

    async def update_trade(
        self, state: PaperTradeState, notification: PaperNotification | None = None
    ) -> None:
        assert state.id is not None
        self.trades[state.id] = state
        if notification is not None:
            if not any(
                n.dedupe_key == notification.dedupe_key
                for n in self.notifications
            ):
                self.notifications.append(notification)

    async def list_open_trades(self):
        return [
            t
            for t in sorted(self.trades.values(), key=lambda x: x.id or 0)
            if t.status in ("ARMED", "OPEN")
        ]

    async def get_bars(self, symbol: str, start_ms: int, end_ms: int | None = None):
        rows = self.bars.get(symbol, [])
        return [
            r
            for r in rows
            if r["open_time"] >= start_ms
            and (end_ms is None or r["open_time"] <= end_ms)
        ]

    async def is_symbol_delisted(self, symbol: str) -> bool:
        return symbol in self.delisted


@pytest.mark.asyncio
async def test_engine_creates_a_and_b_unique_and_cap_skips():
    settings = make_settings()
    sig = SignalForPaper(id=10, symbol="TESTUSDT", trigger_time=T, trigger_price=100.0)
    repo = FakePaperRepo([sig])
    repo.highs[("TESTUSDT", T)] = (101.0, 102.0)
    engine = PaperEngine(lambda: settings, repo, clock=lambda: T + 5000)

    out = await engine.ensure_new_trades(now_ms_value=T + 5000)
    assert out["created"] == 2
    assert len(repo.trades) == 2
    strategies = sorted(t.strategy for t in repo.trades.values())
    assert strategies == [STRATEGY_A, STRATEGY_B]
    a = next(t for t in repo.trades.values() if t.strategy == STRATEGY_A)
    b = next(t for t in repo.trades.values() if t.strategy == STRATEGY_B)
    assert a.entry_ref_price == 100.0 and a.stop_price == pytest.approx(102.0 * 1.01)
    assert b.status == "ARMED" and b.peak_ref_price == 101.0
    assert b.armed_until == T + 90 * BAR_MS
    # Chạy lại không tạo trùng
    out2 = await engine.ensure_new_trades(now_ms_value=T + 6000)
    assert out2["created"] == 0
    assert len(repo.trades) == 2

    # Cap = 1: signal thứ 2 bị skip cả A và B, ghi paper_skips riêng
    sig2 = SignalForPaper(id=11, symbol="TEST2USDT", trigger_time=T + BAR_MS, trigger_price=50.0)
    repo2 = FakePaperRepo([sig, sig2])
    repo2.highs[("TESTUSDT", T)] = (101.0, 102.0)
    repo2.highs[("TEST2USDT", T + BAR_MS)] = (51.0, 52.0)
    capped = make_settings(paper_max_open_per_strategy=1)
    engine2 = PaperEngine(lambda: capped, repo2, clock=lambda: T + BAR_MS)
    out3 = await engine2.ensure_new_trades(now_ms_value=T + BAR_MS)
    assert out3["created"] == 2
    assert out3["skipped"] == 2
    assert repo2.skips[(11, STRATEGY_A)] == "MAX_OPEN"
    assert repo2.skips[(11, STRATEGY_B)] == "MAX_OPEN"

    # Mặc định 0 = không giới hạn
    repo3 = FakePaperRepo([sig, sig2])
    repo3.highs[("TESTUSDT", T)] = (101.0, 102.0)
    repo3.highs[("TEST2USDT", T + BAR_MS)] = (51.0, 52.0)
    engine3 = PaperEngine(lambda: make_settings(), repo3, clock=lambda: T + BAR_MS)
    out4 = await engine3.ensure_new_trades(now_ms_value=T + BAR_MS)
    assert out4["created"] == 4 and out4["skipped"] == 0


@pytest.mark.asyncio
async def test_engine_b_confirm_sends_dump_confirm_and_no_retro_after_restart():
    settings = make_settings(tg_notify_dump_confirm=True)
    sig = SignalForPaper(id=7, symbol="TESTUSDT", trigger_time=T, trigger_price=100.0)
    repo = FakePaperRepo([])
    repo.highs[("TESTUSDT", T)] = (100.0, 101.0)
    engine = PaperEngine(lambda: settings, repo, clock=lambda: T + 20 * BAR_MS)
    # Tạo tay B ARMED (coi như đã lưu trước restart)
    b = create_b_trade(
        signal_id=7, symbol="TESTUSDT", trigger_time=T, trigger_price=100.0,
        high_t=100.0, settings=settings,
    )
    await repo.save_trade(b)
    # bars: t-1, t context taker=0.5; t+1..t+9 no confirm; t+10 confirm
    bars = [
        mkbar(T - 2 * BAR_MS, qv=1000, tb=500),
        mkbar(T - BAR_MS, qv=1000, tb=500),
    ]
    for i in range(1, 10):
        bars.append(mkbar(T + (i - 1) * BAR_MS, open_p=100, high=100.5, low=99.5, close=100, qv=1000, tb=600))
    # confirm bar t+10: close=97.5 (peak 100.5? cập nhật high 100.5 → dd -2.99%), taker3 thấp
    bars.append(mkbar(T + 9 * BAR_MS, open_p=100, high=100.2, low=97.0, close=97.5, qv=1000, tb=100))
    repo.add_bars("TESTUSDT", bars)
    now = T + 10 * BAR_MS + 2000  # trong lag 30s
    out = await engine.process_open_trades(now_ms_value=now)
    assert out["opened"] == 1
    trade = list(repo.trades.values())[0]
    assert trade.status == "OPEN"
    assert trade.opened_at == T + 10 * BAR_MS
    assert len(repo.notifications) == 1
    n = repo.notifications[0]
    assert n.kind == "DUMP_CONFIRM" and n.dedupe_key == "DUMP_CONFIRM:7"
    assert "DUMP CONFIRM #7" in n.text
    # Restart: gọi lại process với cùng now không tạo entry trùng/notification trùng
    await engine.process_open_trades(now_ms_value=now)
    assert len(repo.trades) == 1
    assert len(repo.notifications) == 1

    # Signal cũ có confirm bar nhưng bị lỡ lag > 30s → EXPIRED MISSED_DATA, không retro
    repo2 = FakePaperRepo([])
    b2 = create_b_trade(
        signal_id=8, symbol="TESTUSDT", trigger_time=T, trigger_price=100.0,
        high_t=100.0, settings=settings,
    )
    await repo2.save_trade(b2)
    repo2.add_bars("TESTUSDT", bars)
    engine2 = PaperEngine(lambda: settings, repo2)
    late_now = T + 10 * BAR_MS + 31_000
    out2 = await engine2.process_open_trades(now_ms_value=late_now)
    assert out2["expired"] == 1
    t2 = list(repo2.trades.values())[0]
    assert t2.status == "EXPIRED"
    assert t2.meta["expired_reason"] == "MISSED_DATA"
    assert t2.opened_at is None
    assert repo2.notifications == []


@pytest.mark.asyncio
async def test_engine_replays_a_exit_and_no_open_after_hard_timeout():
    settings = make_settings()
    sig = SignalForPaper(id=1, symbol="TESTUSDT", trigger_time=T, trigger_price=100.0)
    repo = FakePaperRepo([sig])
    repo.highs[("TESTUSDT", T)] = (101.0, 102.0)
    engine = PaperEngine(lambda: settings, repo, clock=lambda: T + 70 * BAR_MS)
    await engine.ensure_new_trades(now_ms_value=T)
    a = next(t for t in repo.trades.values() if t.strategy == STRATEGY_A)
    assert a.id is not None
    # Chỉ có nến t+1..t+60 (nến cuối TIME close=95)
    bars = []
    for i in range(1, 60):
        bars.append(mkbar(T + (i - 1) * BAR_MS, open_p=99, high=100, low=98, close=99))
    bars.append(mkbar(T + 59 * BAR_MS, open_p=96, high=97, low=95, close=95))
    repo.add_bars("TESTUSDT", bars)
    now = T + 60 * BAR_MS + 1000
    await engine.process_open_trades(now_ms_value=now)
    a2 = repo.trades[a.id]
    assert a2.status == "CLOSED" and a2.exit_reason == "TIME"
    assert a2.closed_at == T + 60 * BAR_MS
    # B chưa hết arm 90' → vẫn ARMED
    b = next(t for t in repo.trades.values() if t.strategy == STRATEGY_B)
    assert b.status == "ARMED"
    # Quá 90' không confirm → EXPIRED; không trade nào còn ARMED/OPEN
    await engine.process_open_trades(now_ms_value=T + 90 * BAR_MS)
    b = repo.trades[b.id]
    assert b.status == "EXPIRED" and b.meta["expired_reason"] == "NO_CONFIRM"
    assert await repo.list_open_trades() == []


@pytest.mark.asyncio
async def test_engine_missing_expiry_bar_cancels_missed_data_not_open():
    settings = make_settings()
    repo = FakePaperRepo([])
    a = create_a_trade(
        signal_id=3, symbol="TESTUSDT", trigger_time=T, trigger_price=100.0,
        high_t=101.0, high_5m=102.0, settings=settings,
    )
    a.id = await repo.save_trade(a)
    # Có nến t+1 nhưng thiếu nến expiry t+60; có nến t+61 (open_time = expires)
    repo.add_bars(
        "TESTUSDT",
        [
            mkbar(T, open_p=99, high=100, low=98, close=99),
            mkbar(T + 60 * BAR_MS, open_p=99, high=100, low=98, close=99),
        ],
    )
    engine = PaperEngine(lambda: settings, repo)
    now = T + 61 * BAR_MS
    out = await engine.process_open_trades(now_ms_value=now)
    assert out["cancelled"] == 1
    t = repo.trades[a.id]
    assert t.status == "CANCELLED"
    assert t.meta["cancel_reason"] == "MISSED_DATA"
    assert t.pnl_usd is None
