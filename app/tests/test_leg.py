from __future__ import annotations

import pytest

from app.services.indicators import compute_indicators

BASE_T = 1_700_000_000_000


def bar(i: int, *, close: float, low: float, high: float | None = None, qv: float = 1000.0) -> dict:
    return {
        "open_time": BASE_T + i * 60_000,
        "open": close,
        "high": close if high is None else high,
        "low": low,
        "close": close,
        "volume_base": 1.0,
        "quote_volume": qv,
        "trades": 1,
        "taker_buy_base": 1.0,
        "taker_buy_quote": qv * 0.7,
    }


def test_sideway_12h_then_5m_pump_short_leg():
    # 240 nến: nền low=100; 5 nến cuối tăng nhưng low >102 (trừ nến trước đó)
    bars = [bar(i, close=100.0, low=100.0) for i in range(235)]
    closes = [103.0, 104.0, 105.0, 106.0, 107.0]
    lows = [103.0, 104.0, 105.0, 106.0, 107.0]
    for k, idx in enumerate(range(235, 240)):
        bars.append(bar(idx, close=closes[k], low=lows[k]))
    ind = compute_indicators(bars)
    assert ind.base_low == 100.0
    # nến muộn nhất có low <= base_low*1.02 = 102 là idx 234 (open_time +234')
    assert ind.leg_start_at == BASE_T + 234 * 60_000
    # trigger_time = open_time[239] + 60s = open_time[234] + 6'
    assert ind.leg_duration_min == 6.0
    assert ind.leg_gain_pct == pytest.approx(0.07)


def test_leg_start_includes_current_bar_gives_1_minute():
    bars = [bar(i, close=100.0, low=100.0) for i in range(239)]
    bars.append(bar(239, close=106.0, low=101.5))  # low <= base_low*1.02
    ind = compute_indicators(bars)
    assert ind.leg_start_at == BASE_T + 239 * 60_000
    assert ind.leg_duration_min == 1.0
    assert ind.leg_gain_pct == pytest.approx(0.06)


def test_grind_over_4h_has_leg_duration_over_120():
    bars = []
    for i in range(240):
        # low tăng 5% dần từ 100 → 105; chỉ ~40% đầu còn trong biên 2%
        low = 100.0 * (1.0 + 0.05 * i / 239.0)
        bars.append(bar(i, close=low, low=low))
    ind = compute_indicators(bars)
    assert ind.base_low == 100.0
    assert ind.leg_duration_min is not None
    assert ind.leg_duration_min > 120


def test_leg_23_minutes_pass_and_missing_history():
    bars = [bar(i, close=100.0, low=100.0) for i in range(217)]
    # idx 217 (open_time +217') có low chạm nền; trigger_time = +240'
    bars.append(bar(217, close=100.0, low=101.0))
    for idx in range(218, 240):
        bars.append(bar(idx, close=105.0, low=104.0))
    ind = compute_indicators(bars)
    assert ind.leg_start_at == BASE_T + 217 * 60_000
    assert ind.leg_duration_min == 23.0
    assert ind.leg_gain_pct == pytest.approx(0.05)

    # chưa đủ 65 nến → chưa tính leg (warmup), không bịa mốc
    short = [bar(i, close=100.0, low=100.0) for i in range(40)]
    si = compute_indicators(short)
    assert si.leg_start_at is None
    assert si.leg_duration_min is None
    assert si.leg_gain_pct is None
    assert si.base_low is None

    # đủ 65 nến nhưng <240: dùng số nến hiện có
    partial = [bar(i, close=100.0, low=100.0) for i in range(70)]
    partial.append(bar(70, close=106.0, low=101.0))
    pi = compute_indicators(partial)
    assert pi.base_low == 100.0
    assert pi.leg_start_at == BASE_T + 70 * 60_000
    assert pi.leg_duration_min == 1.0
