"""Chỉ báo thuần trên nến 1m đã đóng (P2-A).

- Không đọc DB/network, không dùng now(); chỉ nhận list bar đã đóng tăng dần.
- Tầng tính toán trả TỶ LỆ THẬP PHÂN cho chg/taker/leg_gain (0.04 = +4%),
  đúng quy ước boundary §3.2; DB/formatter tự đổi sang điểm %.
- Guard chia 0: base_qv_1m=0 hoặc qv_5m=0 → vol_ratio/taker = None, không đủ điều kiện.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

BAR_MS = 60_000
LEG_LOOKBACK_BARS = 240
LEG_BASE_BAND_PCT = 2.0
MIN_BASELINE_BARS = 65  # >=65 nến lịch sử (bao gồm 30 nến baseline tối thiểu)


def _val(bar: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in bar and bar[key] is not None:
            return bar[key]
    return None


def _f(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


@dataclass(slots=True)
class Indicators:
    chg_1m: float | None
    chg_5m: float | None
    chg_15m: float | None
    chg_1h: float | None
    qv_5m: float | None
    base_qv_1m: float | None
    vol_ratio_5m: float | None
    taker_buy_1m: float | None
    taker_buy_3m: float | None
    taker_buy_5m: float | None
    high_5m: float | None
    base_low: float | None
    leg_start_at: int | None
    leg_duration_min: float | None
    leg_gain_pct: float | None
    score: float
    bar_index: int

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_score(
    chg_5m: float | None,
    vol_ratio_5m: float | None,
    taker_buy_5m: float | None,
) -> float:
    """Score 0..100 theo §5.3; thành phần thiếu coi như 0, luôn clamp."""
    chg = chg_5m if chg_5m is not None else 0.0
    vol = vol_ratio_5m if vol_ratio_5m is not None else 1.0
    taker = taker_buy_5m if taker_buy_5m is not None else 0.0
    import math

    chg_part = 40.0 * _clamp(chg / 0.10)
    vol_part = 30.0 * _clamp(math.log10(max(1.0, vol)) / 2.0)
    taker_part = 30.0 * _clamp((taker - 0.50) / 0.30)
    return round(_clamp(chg_part + vol_part + taker_part, 0.0, 100.0), 6)


def _pct_change(closes: list[float], lookback: int) -> float | None:
    if len(closes) <= lookback:
        return None
    base = closes[-lookback - 1]
    if base <= 0:
        return None
    return closes[-1] / base - 1.0


def compute_indicators(
    bars: Sequence[Mapping[str, Any]],
    *,
    lookback_bars: int = LEG_LOOKBACK_BARS,
    base_band_pct: float = LEG_BASE_BAND_PCT,
    min_baseline_bars: int = MIN_BASELINE_BARS,
) -> Indicators:
    """Tính toàn bộ chỉ báo tại nến cuối cùng (nến tín hiệu t)."""
    if not bars:
        raise ValueError("Cần ít nhất 1 nến đã đóng")

    # Chỉ giữ bar hợp lệ có open_time/close; giữ thứ tự đầu vào (đã tăng dần).
    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    qvs: list[float] = []
    tbs: list[float] = []
    open_times: list[int] = []
    for bar in bars:
        open_time = _val(bar, "open_time")
        close = _f(_val(bar, "close"))
        if open_time is None or close is None:
            continue
        open_times.append(int(open_time))
        closes.append(close)
        highs.append(_f(_val(bar, "high")) or close)
        lows.append(_f(_val(bar, "low")) or close)
        qvs.append(_f(_val(bar, "quote_volume", "qv")) or 0.0)
        tbs.append(_f(_val(bar, "taker_buy_quote", "tb")) or 0.0)

    n = len(closes)
    if n == 0:
        raise ValueError("Cần ít nhất 1 nến hợp lệ")

    chg_1m = _pct_change(closes, 1)
    chg_5m = _pct_change(closes, 5)
    chg_15m = _pct_change(closes, 15)
    chg_1h = _pct_change(closes, 60)

    qv_5m: float | None = sum(qvs[-5:]) if n >= 5 else None
    high_5m: float | None = max(highs[-5:]) if n >= 5 else None

    # base_qv_1m: median 60 nến t-64..t-5 (loại 5 nến gần nhất), cần >=30 nến.
    base_slice = qvs[-65:-5] if n >= 65 else qvs[:-5] if n > 5 else []
    base_qv_1m: float | None = (
        _median(base_slice) if len(base_slice) >= 30 else None
    )
    if base_qv_1m is not None and base_qv_1m <= 0:
        vol_ratio_5m = None
    elif base_qv_1m is not None and qv_5m is not None:
        vol_ratio_5m = qv_5m / (5.0 * base_qv_1m)
    else:
        vol_ratio_5m = None

    taker_buy_1m: float | None = None
    if qvs[-1] > 0:
        taker_buy_1m = tbs[-1] / qvs[-1]

    taker_buy_3m: float | None = None
    if n >= 3:
        sum_qv_3 = sum(qvs[-3:])
        if sum_qv_3 > 0:
            taker_buy_3m = sum(tbs[-3:]) / sum_qv_3

    taker_buy_5m: float | None = None
    if qv_5m is not None and qv_5m > 0:
        taker_buy_5m = sum(tbs[-5:]) / qv_5m

    # Leg: cửa sổ 240 nến gồm nến t; cần >=65 nến lịch sử.
    base_low: float | None = None
    leg_start_at: int | None = None
    leg_duration_min: float | None = None
    leg_gain_pct: float | None = None
    if n >= min_baseline_bars:
        window_start = max(0, n - lookback_bars)
        win_lows = lows[window_start:]
        win_times = open_times[window_start:]
        base_low = min(win_lows)
        threshold = base_low * (1.0 + base_band_pct / 100.0)
        for idx in range(len(win_lows) - 1, -1, -1):
            if win_lows[idx] <= threshold:
                leg_start_at = int(win_times[idx])
                break
        if leg_start_at is not None:
            trigger_time = open_times[-1] + BAR_MS
            leg_duration_min = (trigger_time - leg_start_at) / BAR_MS
            if base_low > 0:
                leg_gain_pct = closes[-1] / base_low - 1.0

    score = compute_score(chg_5m, vol_ratio_5m, taker_buy_5m)
    return Indicators(
        chg_1m=chg_1m,
        chg_5m=chg_5m,
        chg_15m=chg_15m,
        chg_1h=chg_1h,
        qv_5m=qv_5m,
        base_qv_1m=base_qv_1m,
        vol_ratio_5m=vol_ratio_5m,
        taker_buy_1m=taker_buy_1m,
        taker_buy_3m=taker_buy_3m,
        taker_buy_5m=taker_buy_5m,
        high_5m=high_5m,
        base_low=base_low,
        leg_start_at=leg_start_at,
        leg_duration_min=leg_duration_min,
        leg_gain_pct=leg_gain_pct,
        score=score,
        bar_index=n - 1,
    )
