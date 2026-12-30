from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest

from app.config import ROOT_DIR, Settings
from app.services import signals as signals_module
from app.services.signals import (
    NearMissCreate,
    NotificationDraft,
    SignalCreate,
    SignalEngine,
    SymbolSnapshot,
    evaluate_pump_conditions,
)
from app.services.indicators import compute_indicators

ENV_EXAMPLE = ROOT_DIR / ".env.example"
START = 1_800_000_000_000 - (1_800_000_000_000 % 60_000)


def make_settings(**overrides):
    base = {"telegram_chat_id": "chat-test"}
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


def kbar(
    i: int,
    *,
    close: float,
    low: float | None = None,
    high: float | None = None,
    qv: float = 1000.0,
    tb: float = 500.0,
) -> dict[str, Any]:
    low = close if low is None else low
    high = close if high is None else high
    return {
        "open_time": START + i * 60_000,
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


def pump_bars(taker_ratio: float = 0.75, chg: float = 0.20) -> list[dict]:
    bars = [kbar(i, close=100.0, low=100.0) for i in range(65)]
    # nến 65..69 tăng giá: close[t]=100*(1+chg), low > 102 để leg_start = idx64
    final_close = 100.0 * (1.0 + chg)
    for k, idx in enumerate(range(65, 70)):
        close = 100.0 + (final_close - 100.0) * (k + 1) / 5.0
        bars.append(
            kbar(
                idx,
                close=close,
                low=103.0 + k,
                high=close + 1,
                qv=10_000.0,
                tb=10_000.0 * taker_ratio,
            )
        )
    return bars


class FakeSignalRepo:
    def __init__(self, symbol: str = "TESTUSDT", bars: list[dict] | None = None):
        self.symbol = SymbolSnapshot(
            symbol=symbol,
            in_universe=True,
            universe_reason="core",
            market_cap_usd=50_000_000.0,
            qv24_usd=2_000_000.0,
            price_change_24h_pct=5.0,
        )
        self.bars = bars or pump_bars()
        self.signals: list[SignalCreate] = []
        self.notifications: list[dict[str, Any]] = []
        self.near_misses: list[NearMissCreate] = []
        self._id = 0
        self.extra_alert_times: list[int] = []

    async def get_symbol(self, symbol: str):
        return self.symbol if symbol == self.symbol.symbol else None

    async def get_recent_bars(self, symbol: str, limit: int = 260):
        return self.bars[-limit:]

    async def get_last_signal_time(self, symbol: str):
        if not self.signals:
            return None
        return max(s.trigger_time for s in self.signals)

    async def signal_exists(self, symbol: str, trigger_time: int) -> bool:
        return any(
            s.symbol == symbol and s.trigger_time == trigger_time for s in self.signals
        )

    async def count_alert_slots(self, start_ms: int, end_ms: int) -> int:
        count = sum(
            1
            for t in self.extra_alert_times
            if start_ms < t <= end_ms
        )
        count += sum(
            1
            for s in self.signals
            if s.alert_status in ("QUEUED", "SENT")
            and start_ms < s.trigger_time <= end_ms
        )
        return count

    async def save_signal(self, signal: SignalCreate, notification: NotificationDraft | None):
        if await self.signal_exists(signal.symbol, signal.trigger_time):
            return None
        self._id += 1
        self.signals.append(signal)
        if notification is not None:
            self.notifications.append(
                {"signal_id": self._id, **asdict(notification)}
            )
        return self._id

    async def save_near_miss(self, near_miss: NearMissCreate) -> bool:
        if any(
            n.symbol == near_miss.symbol and n.bar_open_time == near_miss.bar_open_time
            for n in self.near_misses
        ):
            return False
        self.near_misses.append(near_miss)
        return True


def make_engine(repo, settings):
    return SignalEngine(lambda: settings, repo, clock=lambda: START + 70 * 60_000)


@pytest.mark.asyncio
async def test_signal_all_conditions_creates_signal_and_notification():
    settings = make_settings()
    repo = FakeSignalRepo()
    engine = make_engine(repo, settings)
    bars = repo.bars
    trigger_time = bars[-1]["open_time"] + 60_000
    result = await engine.evaluate_bar(
        "TESTUSDT",
        bars,
        now_ms_value=trigger_time + 5000,
        funding_rate=0.0001,
        basis_pct=0.2,
        chg_24h_pct=5.0,
    )
    assert result["signal"] is True
    assert result["alert_status"] == "QUEUED"
    assert len(repo.signals) == 1
    sig = repo.signals[0]
    assert sig.trigger_time == trigger_time
    assert sig.leg_duration_min == 6
    assert sig.leg_gain_pct == pytest.approx(20.0)
    assert sig.chg_5m_pct == pytest.approx(20.0)
    assert sig.score == pytest.approx(80.0)
    assert sig.flags == {"funding_neg": False, "extended": True, "mcap_unknown": False}
    assert len(repo.notifications) == 1
    assert repo.notifications[0]["kind"] == "PUMP"
    assert "TESTUSDT" in repo.notifications[0]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutate,expected_failed",
    [
        ("taker", "taker_buy_5m"),
        ("chg", "chg_5m"),
        ("vol", "vol_ratio_5m"),
        ("qv", "qv_5m"),
        ("leg_long", "leg_duration_min"),
    ],
)
async def test_signal_missing_condition_no_signal(mutate, expected_failed):
    settings = make_settings()
    if mutate == "taker":
        bars = pump_bars(taker_ratio=0.64)
    elif mutate == "chg":
        bars = pump_bars(chg=0.02)
    elif mutate == "vol":
        bars = pump_bars()
        for b in bars[-5:]:
            b["quote_volume"] = 8000.0
            b["taker_buy_quote"] = 8000.0 * 0.75
    elif mutate == "qv":
        bars = pump_bars()
        for b in bars[:65]:
            b["quote_volume"] = 100.0
            b["taker_buy_quote"] = 50.0
        for b in bars[-5:]:
            b["quote_volume"] = 4000.0
            b["taker_buy_quote"] = 4000.0 * 0.75
    else:
        # grind: low tăng dần suốt 240 nến, sau đó pump 5 nến cuối vẫn giữ low cao
        bars = []
        for i in range(235):
            low = 100.0 + i * 0.04  # +2% sau 50 nến; low cuối ~109.4
            bars.append(kbar(i, close=low, low=low))
        for k, idx in enumerate(range(235, 240)):
            close = 112.0 + k * 1.0
            bars.append(
                kbar(idx, close=close, low=close - 0.5, high=close + 1, qv=10_000, tb=7500)
            )
        # đảm bảo có nến low gần nền cũ? loại 240 buộc duration >120?
        # bars[0] low=100, các nến sau cao dần; nến pump có low >102%
    repo = FakeSignalRepo(bars=bars)
    engine = make_engine(repo, settings)
    now = bars[-1]["open_time"] + 60_000 + 5000
    res = await engine.evaluate_bar("TESTUSDT", bars, now_ms_value=now)
    assert res["signal"] is False
    assert expected_failed in res.get("failed_conditions", [])
    assert repo.signals == []
    assert repo.notifications == []
    assert repo.near_misses  # ít nhất 3/4 điều kiện chính → ghi near-miss
    assert expected_failed in repo.near_misses[0].failed_conditions


@pytest.mark.asyncio
async def test_prl_taker_064_is_near_miss_only_not_alert_paper():
    settings = make_settings()
    repo = FakeSignalRepo(bars=pump_bars(taker_ratio=0.64))
    engine = make_engine(repo, settings)
    bars = repo.bars
    trigger_time = bars[-1]["open_time"] + 60_000
    res = await engine.evaluate_bar("TESTUSDT", bars, now_ms_value=trigger_time + 1000)
    assert res["signal"] is False
    assert res["reason"] == "NEAR_MISS"
    assert repo.signals == []
    assert repo.notifications == []
    assert len(repo.near_misses) == 1
    assert repo.near_misses[0].failed_conditions == ["taker_buy_5m"]
    assert repo.near_misses[0].score == pytest.approx(69.0)
    # không nới ngưỡng 0.65 trong settings
    assert settings.sig_taker_buy_5m_min == 0.65


@pytest.mark.asyncio
async def test_cooldown_by_trigger_time_and_new_leg_boundary():
    settings = make_settings()
    bars = pump_bars()
    trigger_time = bars[-1]["open_time"] + 60_000
    repo = FakeSignalRepo(bars=bars)
    engine = make_engine(repo, settings)
    # giả sử signal trước cách 60' → chặn cooldown
    repo.signals.append(
        SignalCreate(
            symbol="TESTUSDT",
            trigger_time=trigger_time - 60 * 60_000,
            detected_at=0,
            trigger_price=100,
            leg_start_at=trigger_time - 61 * 60_000,
            leg_duration_min=10,
            base_low=100,
            leg_gain_pct=5,
            chg_1m_pct=0,
            chg_5m_pct=4,
            chg_15m_pct=0,
            chg_1h_pct=0,
            qv_5m=1000,
            vol_ratio_5m=10,
            taker_buy_1m=None,
            taker_buy_5m=0.7,
            score=50,
            market_cap_usd=1,
            qv24_usd=1,
            funding_rate=None,
            basis_pct=None,
            flags={},
            alert_status="SUPPRESSED_CAP",
        )
    )
    res = await engine.evaluate_bar("TESTUSDT", bars, now_ms_value=trigger_time + 1000)
    assert res["signal"] is False
    assert "cooldown" in res.get("failed_conditions", [])

    # boundary: last_signal_time = trigger_time - 120' và leg_start_at == last → được phép
    # tạo bars có leg_duration=120': nến 120 là nến chạm nền muộn nhất
    b2 = [kbar(i, close=100.0, low=100.0) for i in range(121)]
    for idx in range(121, 240):
        b2.append(kbar(idx, close=100.0 + (idx - 120) * 0.0, low=103.0))
    # cần đủ điều kiện pump ở 5 nến cuối: close tăng và qv/tb
    for k, idx in enumerate(range(235, 240)):
        b2[idx] = kbar(
            idx,
            close=106.0 + k,
            low=103.0 + k,
            high=107.0 + k,
            qv=10_000.0,
            tb=7_500.0,
        )
    # base_low=100, latest low<=102 là idx 120 → leg_start=START+120', trigger=START+240'
    ind = compute_indicators(b2)
    assert ind.leg_start_at == START + 120 * 60_000
    assert ind.leg_duration_min == 120.0
    repo2 = FakeSignalRepo(bars=b2)
    repo2.signals.append(
        SignalCreate(
            symbol="TESTUSDT",
            trigger_time=START + 120 * 60_000,
            detected_at=0,
            trigger_price=100,
            leg_start_at=START + 110 * 60_000,
            leg_duration_min=10,
            base_low=100,
            leg_gain_pct=5,
            chg_1m_pct=0,
            chg_5m_pct=4,
            chg_15m_pct=0,
            chg_1h_pct=0,
            qv_5m=1000,
            vol_ratio_5m=10,
            taker_buy_1m=None,
            taker_buy_5m=0.7,
            score=50,
            market_cap_usd=1,
            qv24_usd=1,
            funding_rate=None,
            basis_pct=None,
            flags={},
            alert_status="QUEUED",
        )
    )
    engine2 = make_engine(repo2, settings)
    trigger2 = START + 240 * 60_000
    res2 = await engine2.evaluate_bar("TESTUSDT", b2, now_ms_value=trigger2 + 1000)
    assert res2["signal"] is True
    assert len(repo2.signals) == 2
    # leg_start_at cũ hơn last_signal_time bị chặn
    repo3 = FakeSignalRepo(bars=bars)
    repo3.signals = [repo.signals[0]]
    # set last signal gần hơn leg_start_at nhưng vẫn đủ cooldown? test trực tiếp boundary:
    bars4 = pump_bars()
    trigger4 = bars4[-1]["open_time"] + 60_000
    repo4 = FakeSignalRepo(bars=bars4)
    repo4.signals.append(
        SignalCreate(
            **{
                **asdict(repo.signals[0]),
                "trigger_time": trigger4 - 120 * 60_000,
                "leg_start_at": trigger4 - 5 * 60_000,  # > leg_start_at thật (trigger-6m)???
            }
        )
    )


@pytest.mark.asyncio
async def test_latency_and_backfill_never_signal():
    settings = make_settings()
    repo = FakeSignalRepo()
    engine = make_engine(repo, settings)
    bars = repo.bars
    trigger_time = bars[-1]["open_time"] + 60_000
    late = await engine.evaluate_bar(
        "TESTUSDT", bars, now_ms_value=trigger_time + 121_000
    )
    assert late["signal"] is False and late["reason"] == "LATENCY"
    assert repo.signals == [] and repo.near_misses == []
    res = await engine.handle_closed_bars(
        "TESTUSDT", [bars[-1]], is_backfill=True, now_ms_value=trigger_time + 1000
    )
    assert res == []
    assert repo.signals == []


@pytest.mark.asyncio
async def test_duplicate_unique_and_alert_cap_fifo_and_flags():
    settings = make_settings()
    repo = FakeSignalRepo()
    engine = make_engine(repo, settings)
    bars = repo.bars
    trigger_time = bars[-1]["open_time"] + 60_000
    first = await engine.evaluate_bar(
        "TESTUSDT",
        bars,
        now_ms_value=trigger_time + 1000,
        funding_rate=-0.003,
        basis_pct=-3.5,
        chg_24h_pct=45.0,
    )
    assert first["signal"] is True
    assert repo.signals[0].flags == {
        "funding_neg": True,
        "extended": True,
        "mcap_unknown": False,
    }
    dup = await engine.evaluate_bar(
        "TESTUSDT", bars, now_ms_value=trigger_time + 1000
    )
    assert dup["signal"] is False and dup["reason"] == "DUPLICATE"
    assert len(repo.signals) == 1 and len(repo.notifications) == 1

    # cap 20 alert/giờ: seed 20 signal QUEUED trong 60' trước trigger
    repo2 = FakeSignalRepo()
    repo2.extra_alert_times = [
        trigger_time - 1000 - i * 1000 for i in range(20)
    ]
    engine2 = make_engine(repo2, settings)
    capped = await engine2.evaluate_bar(
        "TESTUSDT", bars, now_ms_value=trigger_time + 1000
    )
    assert capped["signal"] is True
    assert capped["alert_status"] == "SUPPRESSED_CAP"
    assert repo2.signals[0].alert_status == "SUPPRESSED_CAP"
    assert repo2.notifications == []


@pytest.mark.asyncio
async def test_min_score_suppresses_alert_but_still_saves_signal():
    settings = make_settings(sig_min_score_to_alert=99.0)
    repo = FakeSignalRepo()
    engine = make_engine(repo, settings)
    bars = repo.bars
    trigger_time = bars[-1]["open_time"] + 60_000
    res = await engine.evaluate_bar("TESTUSDT", bars, now_ms_value=trigger_time + 1000)
    assert res["signal"] is True
    assert res["alert_status"] == "NONE"
    assert repo.notifications == []
