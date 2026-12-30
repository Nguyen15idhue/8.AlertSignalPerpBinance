from __future__ import annotations

from app.services.indicators import compute_indicators, compute_score

BASE_T = 1_700_000_000_000


def make_bar(i: int, *, close: float = 100.0, low: float = 99.0, high: float = 101.0,
             qv: float = 1000.0, tb: float = 500.0) -> dict:
    return {
        "open_time": BASE_T + i * 60_000,
        "open": close,
        "high": high,
        "low": low,
        "close": close,
        "volume_base": 1.0,
        "quote_volume": qv,
        "trades": 1,
        "taker_buy_base": 1.0,
        "taker_buy_quote": tb,
    }


def test_indicators_hand_calculated_values():
    bars = []
    for i in range(65):
        bars.append(make_bar(i))
    # 5 nến cuối: giá 102→110 (+10% so với close[t-5]=100), qv 10k, tb 7.5k
    for j, idx in enumerate(range(65, 70)):
        close = 102.0 + j * 2.0
        bars.append(
            make_bar(idx, close=close, low=close - 1, high=close + 1, qv=10_000, tb=7_500)
        )
    ind = compute_indicators(bars)
    assert ind.chg_1m == (110.0 / 108.0 - 1.0)
    assert ind.chg_5m == (110.0 / 100.0 - 1.0)
    assert ind.chg_15m is not None
    assert ind.chg_1h is not None
    assert ind.qv_5m == 50_000.0
    assert ind.base_qv_1m == 1000.0  # loại 5 nến gần nhất
    assert ind.vol_ratio_5m == 10.0
    assert ind.taker_buy_1m == 0.75
    assert ind.taker_buy_3m == 0.75
    assert ind.taker_buy_5m == 0.75
    assert ind.high_5m == 111.0
    assert ind.score == 80.0
    assert ind["score"] == 80.0
    assert ind.to_dict()["chg_5m"] == ind.chg_5m


def test_base_median_excludes_last_5_and_zero_guards():
    # 60 nến nền qv=1000; 5 nến cuối qv rất lớn → base vẫn 1000
    bars = [make_bar(i) for i in range(65)]
    for i in range(65, 70):
        bars.append(make_bar(i, qv=100_000, tb=50_000))
    ind = compute_indicators(bars)
    assert ind.base_qv_1m == 1000.0
    assert ind.vol_ratio_5m == 100.0

    # base=0 → không chia 0
    zero_bars = [make_bar(i, qv=0, tb=0) for i in range(65)]
    for i in range(65, 70):
        zero_bars.append(make_bar(i, qv=4000, tb=2800))
    zb = compute_indicators(zero_bars)
    assert zb.base_qv_1m == 0.0
    assert zb.vol_ratio_5m is None
    assert zb.taker_buy_5m == 0.7

    # qv_5m=0 → taker None, không chia 0
    q0 = [make_bar(i) for i in range(65)]
    for i in range(65, 70):
        q0.append(make_bar(i, qv=0, tb=0))
    q0i = compute_indicators(q0)
    assert q0i.qv_5m == 0.0
    assert q0i.taker_buy_5m is None
    assert q0i.vol_ratio_5m == 0.0

    # chưa đủ 30 nến baseline → base None, vol None
    short = [make_bar(i) for i in range(20)]
    si = compute_indicators(short)
    assert si.base_qv_1m is None
    assert si.vol_ratio_5m is None
    assert si.qv_5m == 5000.0


def test_score_clamp_and_parts():
    assert compute_score(-0.5, 0.2, 0.1) == 0.0
    assert compute_score(0.5, 1000.0, 1.0) == 100.0
    assert compute_score(0.04, 10.0, 0.65) == 16.0 + 15.0 + 15.0
    assert compute_score(0.10, 100.0, 0.80) == 100.0
    assert compute_score(None, None, None) == 0.0


def test_indicators_requires_bars():
    import pytest

    with pytest.raises(ValueError):
        compute_indicators([])
