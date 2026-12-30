from __future__ import annotations

import pytest

from app.services.outcomes import compute_label, evaluate_outcome

BAR_MS = 60_000
TRIGGER = 1_800_000_000_000


def make_window(
    *,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.0,
    count: int = 120,
) -> list[dict]:
    return [
        {
            "open_time": TRIGGER + i * BAR_MS,
            "high": high,
            "low": low,
            "close": close,
        }
        for i in range(count)
    ]


def run(bars, *, now_offset_min=125, trigger_price=100.0, leg_start_at=None):
    return evaluate_outcome(
        bars,
        trigger_time=TRIGGER,
        trigger_price=trigger_price,
        leg_start_at=leg_start_at,
        now_ms_value=TRIGGER + now_offset_min * BAR_MS,
    )


def test_trigger_bar_high_low_ignored_no_lookahead():
    bars = make_window(high=101.0, low=99.0, close=100.0)
    # Nến tín hiệu (open_time = TRIGGER - 60s) có wick cực đại/đáy cực thấp
    trigger_bar = {
        "open_time": TRIGGER - BAR_MS,
        "high": 200.0,
        "low": 50.0,
        "close": 100.0,
    }
    res = run([trigger_bar] + bars, now_offset_min=125)
    assert res.status == "DONE"
    assert res.peak_price == 101.0
    assert res.trough_price == 99.0
    assert res.peak_pct == pytest.approx(1.0)
    assert res.label == "DI_NGANG"


def test_returns_exact_close_t_plus_k_and_timing():
    bars = make_window(high=100.0, low=100.0, close=100.0)
    # đổi close tại các mốc t+5, t+15, t+30, t+60, t+120
    for k, val in ((5, 105.0), (15, 110.0), (30, 90.0), (60, 95.0), (120, 120.0)):
        idx = k - 1  # nến t+k có open_time = trigger + (k-1)*60s
        bars[idx]["close"] = val
    res = run(bars, now_offset_min=130)
    assert res.ret_5m_pct == pytest.approx(5.0)
    assert res.ret_15m_pct == pytest.approx(10.0)
    assert res.ret_30m_pct == pytest.approx(-10.0)
    assert res.ret_60m_pct == pytest.approx(-5.0)
    assert res.ret_120m_pct == pytest.approx(20.0)


def test_xa_peak_trough_after_peak_and_timing():
    bars = make_window(high=100.0, low=100.0, close=100.0)
    # peak tại nến thứ 10 sau trigger (open=TRIGGER+9'), high=103 (+3%), low cùng nến 80 (không được lấy làm trough!)
    bars[9]["high"] = 103.0
    bars[9]["low"] = 80.0
    # trough tại nến thứ 20 sau trigger (open=TRIGGER+19'), low=95 (-5% so trigger)
    bars[19]["low"] = 95.0
    res = run(bars, now_offset_min=125, leg_start_at=TRIGGER - 30 * BAR_MS)
    assert res.status == "DONE"
    assert res.peak_price == 103.0
    assert res.peak_at == TRIGGER + 10 * BAR_MS
    assert res.peak_pct == pytest.approx(3.0)
    assert res.trough_price == 95.0
    assert res.trough_at == TRIGGER + 20 * BAR_MS
    assert res.max_dd_from_peak_pct == pytest.approx((95.0 / 103.0 - 1) * 100)
    assert res.trough_vs_trigger_pct == pytest.approx(-5.0)
    assert res.time_to_peak_min == 10
    assert res.time_to_trough_min == 20
    assert res.pump_duration_min == 40
    assert res.dump_duration_min == 10
    assert res.label == "XA"  # did_dump true, did_up false (peak +3 <5)


def test_vua_len_vua_xa_bay_tiep_di_ngang_labels():
    # VUA_LEN_VUA_XA: peak +10%, trough -18% từ đỉnh và -10% so trigger
    bars = make_window()
    bars[5]["high"] = 110.0
    bars[10]["low"] = 90.0
    assert run(bars).label == "VUA_LEN_VUA_XA"

    # BAY_TIEP: peak +10%, sau đó chỉ giảm còn +4% so trigger (không đủ -2% dưới trigger)
    bars2 = make_window()
    bars2[5]["high"] = 110.0
    bars2[10]["low"] = 104.0
    assert run(bars2).label == "BAY_TIEP"

    # DI_NGANG: đi ngang
    assert run(make_window(high=101, low=99)).label == "DI_NGANG"


def test_label_boundaries_inclusive():
    assert compute_label(max_up_pct=5.0, max_dd_from_peak_pct=-5.0, trough_vs_trigger_pct=-2.0) == "VUA_LEN_VUA_XA"
    assert compute_label(max_up_pct=4.999, max_dd_from_peak_pct=-5.0, trough_vs_trigger_pct=-2.0) == "XA"
    assert compute_label(max_up_pct=5.0, max_dd_from_peak_pct=-4.999, trough_vs_trigger_pct=-2.0) == "BAY_TIEP"
    assert compute_label(max_up_pct=5.0, max_dd_from_peak_pct=-5.0, trough_vs_trigger_pct=-1.999) == "BAY_TIEP"
    assert compute_label(max_up_pct=None, max_dd_from_peak_pct=None, trough_vs_trigger_pct=None) == "DI_NGANG"


def test_peak_at_last_bar_has_no_trough_or_dump():
    bars = make_window(high=100.0, low=99.0, close=100.0)
    bars[-1]["high"] = 110.0  # peak ở nến t+120, không có nến sau
    res = run(bars, now_offset_min=125)
    assert res.peak_price == 110.0
    assert res.trough_price is None
    assert res.max_dd_from_peak_pct == 0.0
    assert res.dump_duration_min is None
    assert res.trough_vs_trigger_pct is None
    assert res.label == "BAY_TIEP"


def test_pending_and_incomplete_and_buffer_boundaries():
    bars = make_window(count=119)  # thiếu 1 nến
    # sau trigger 121' (chưa đủ buffer 2' + thiếu nến) vẫn PENDING
    assert run(bars, now_offset_min=121).status == "PENDING"
    # đủ 120 nến nhưng chưa qua buffer 2' → PENDING
    full = make_window(count=120)
    assert run(full, now_offset_min=121.9).status == "PENDING"
    assert run(full, now_offset_min=122).status == "DONE"
    # thiếu nến, quá 240' → INCOMPLETE, label NULL
    inc = run(bars, now_offset_min=240)
    assert inc.status == "INCOMPLETE"
    assert inc.label is None
    # Dữ liệu đủ nhưng bị bù muộn sau deadline 240' vẫn chốt INCOMPLETE (hết hạn là chốt)
    late_full = run(full, now_offset_min=241)
    assert late_full.status == "INCOMPLETE"
    assert late_full.label is None


def test_dump_after_120_minutes_not_xa():
    # Trong 120' không có xả đủ mạnh; cú xả chỉ xảy ra sau 120' (không nằm trong window)
    bars = make_window(high=101, low=99)
    after_dump = {
        "open_time": TRIGGER + 125 * BAR_MS,
        "high": 99.0,
        "low": 80.0,
        "close": 85.0,
    }
    res = run(bars + [after_dump], now_offset_min=130)
    assert res.label in ("DI_NGANG", "BAY_TIEP")
    assert res.label != "XA"
