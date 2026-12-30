from __future__ import annotations

import asyncio

import pytest

from app.binance.rest import BinanceBlockedError
from app.config import ROOT_DIR, Settings
from app.services.poller import (
    KlinePoller,
    SymbolPollState,
    classify_tier,
    compute_slot_limits,
    compute_tier_metrics,
    filter_closed_bars,
    is_bar_late,
    parse_kline_row,
    phase_offset_sec,
)

ENV_EXAMPLE = ROOT_DIR / ".env.example"


def make_settings(**overrides):
    return Settings(_env_file=str(ENV_EXAMPLE), **overrides)


def bar(open_time: int, close: float = 100.0, qv: float = 1000.0) -> list:
    return [
        open_time,
        str(close),
        str(close * 1.01),
        str(close * 0.99),
        str(close),
        "10",
        open_time + 59_999,
        str(qv),
        5,
        "6",
        str(qv * 0.6),
        "0",
    ]


def test_parse_and_filter_closed_bars():
    now = 1_800_000_030_000  # giây :30
    minute = now - now % 60_000
    rows = [
        bar(minute, 100),  # đang chạy
        bar(minute - 60_000, 101),
        bar(minute - 120_000, 102),
        ["bad"],
    ]
    closed = filter_closed_bars(rows, now)
    assert [b["open_time"] for b in closed] == [minute - 120_000, minute - 60_000]
    assert parse_kline_row(["x"]) is None
    assert parse_kline_row(rows[1])["close"] == 101


def test_tier_metrics_and_classify():
    settings = make_settings()
    now = 1_800_000_030_000
    minute = now - now % 60_000
    # 80 nến nền qv=1000, 5 nến cuối tăng giá/volume mạnh
    bars = []
    for i in range(80):
        open_t = minute - (80 - i) * 60_000
        close = 100.0
        qv = 1000.0
        if i >= 75:
            close = 100.0 + (i - 74) * 1.5  # +6% trong 5 nến
            qv = 12_000.0
        bars.append(
            {
                "open_time": open_t,
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "quote_volume": qv,
                "volume_base": 1,
                "trades": 1,
                "taker_buy_base": 1,
                "taker_buy_quote": 1,
            }
        )
    metrics = compute_tier_metrics(bars, settings)
    assert metrics["chg_5m_pct"] == pytest.approx(7.5, abs=0.1)
    assert metrics["vol_ratio_5m"] == pytest.approx(12.0, abs=0.1)
    assert classify_tier(
        metrics, has_recent_signal=False, has_open_or_armed_trade=False, settings=settings
    ) == "HOT"
    assert classify_tier(
        {"chg_5m_pct": 0.2, "chg_15m_pct": 2.0, "vol_ratio_5m": 1.0, "vol_ratio_15m": 1.0},
        has_recent_signal=False,
        has_open_or_armed_trade=False,
        settings=settings,
    ) == "WARM"
    assert classify_tier(
        {"chg_5m_pct": 0.0, "chg_15m_pct": 0.0, "vol_ratio_5m": 1.0, "vol_ratio_15m": 1.0},
        has_recent_signal=False,
        has_open_or_armed_trade=False,
        settings=settings,
    ) == "COLD"
    assert classify_tier(
        {"chg_5m_pct": 0.0, "chg_15m_pct": 0.0, "vol_ratio_5m": 1.0, "vol_ratio_15m": 1.0},
        has_recent_signal=False,
        has_open_or_armed_trade=True,
        settings=settings,
    ) == "HOT"
    assert classify_tier(
        {}, has_recent_signal=True, has_open_or_armed_trade=False, settings=settings
    ) == "HOT"


def test_slot_limits_and_phase_and_latency():
    settings = make_settings()
    slots = compute_slot_limits(300, settings)
    assert slots == {"max_hot": 18, "max_warm": 30}
    total_weight = 300 + 40 + slots["max_hot"] * 12 + slots["max_warm"] * 4
    assert total_weight <= settings.prod_weight_budget_per_min
    assert phase_offset_sec(0, 24) == 2
    assert phase_offset_sec(23, 24) == 25
    assert is_bar_late(0, 180_000, 120) is False
    assert is_bar_late(0, 180_001, 120) is True


class FakeGateway:
    def __init__(self, rows=None, handler=None):
        self.rows = rows or []
        self.handler = handler
        self.calls: list[dict] = []

    async def get_klines(self, symbol, interval="1m", limit=3, **kwargs):
        self.calls.append({"symbol": symbol, "limit": limit, **kwargs})
        if self.handler is not None:
            return await self.handler(symbol, interval, limit, kwargs)
        return self.rows


class FakeRepo:
    def __init__(self, states=None):
        self.states = {s.symbol: s for s in (states or [])}
        self.upserted: dict[str, list[dict]] = {}
        self.collector_updates: list[dict] = []
        self.armed: set[str] = set()
        self.recent_signals: set[str] = set()
        self.pending: set[str] = set()

    async def list_active_states(self, extra_symbols):
        return [
            SymbolPollState(
                symbol=s.symbol,
                tier=s.tier,
                last_closed_open_time=s.last_closed_open_time,
                backfill_done=s.backfill_done,
                last_poll_at=s.last_poll_at,
            )
            for s in self.states.values()
            if s.backfill_done or s.symbol not in extra_symbols or True
        ]

    async def upsert_klines(self, symbol, bars):
        self.upserted.setdefault(symbol, []).extend(bars)
        return len(bars)

    async def update_collector(self, symbol, **fields):
        self.collector_updates.append({"symbol": symbol, **fields})

    async def get_recent_bars(self, symbol, limit=80):
        return []

    async def get_armed_open_symbols(self):
        return set(self.armed)

    async def get_recent_signal_symbols(self, since_ms):
        return set(self.recent_signals)

    async def get_outcome_pending_symbols(self):
        return set(self.pending)


@pytest.mark.asyncio
async def test_poller_polls_closed_bars_updates_late_and_latency():
    now = 1_800_000_030_000
    minute = now - now % 60_000
    rows = [
        bar(minute, 100),  # running
        bar(minute - 60_000, 101),
        bar(minute - 120_000, 102),
    ]
    settings = make_settings()
    gateway = FakeGateway(rows=rows)
    repo = FakeRepo(
        [SymbolPollState(symbol="BTCUSDT", tier="COLD", backfill_done=True)]
    )
    accepted: list[tuple] = []
    late: list[tuple] = []

    async def on_closed(symbol, bars):
        accepted.append((symbol, [b["open_time"] for b in bars]))

    async def on_late(symbol, bars):
        late.append((symbol, [b["open_time"] for b in bars]))

    poller = KlinePoller(
        lambda: settings,
        gateway,
        repo,
        clock=lambda: now,
        on_closed_bars=on_closed,
        on_late_bars=on_late,
    )
    await poller.sync_states(force=True)
    assert "BTCUSDT" in poller.states
    state = poller.states["BTCUSDT"]
    assert state.next_due_ms is not None
    result = await poller.poll_symbol("BTCUSDT", now=now)
    # minute-60k: trigger=minute, lag=30s ≤120 → accepted; minute-120k: trigger=minute-60k, lag=90s ≤120 → accepted
    assert [b["open_time"] for b in result] == [minute - 120_000, minute - 60_000]
    assert repo.upserted["BTCUSDT"][-1]["open_time"] == minute - 60_000
    assert all(b["open_time"] != minute for b in repo.upserted["BTCUSDT"])
    assert accepted and accepted[0][0] == "BTCUSDT"
    assert late == []
    assert state.last_closed_open_time == minute - 60_000
    assert poller.poll_count == 1
    # poll lần 2 không lặp lại bar cũ
    result2 = await poller.poll_symbol("BTCUSDT", now=now + 1000)
    assert result2 == []
    assert state.in_flight is False


@pytest.mark.asyncio
async def test_poller_late_bar_no_signal_callback():
    now = 1_800_000_030_000
    minute = now - now % 60_000
    old_bar = bar(minute - 300_000, 100)  # lag 270s > 120
    settings = make_settings()
    repo = FakeRepo([SymbolPollState(symbol="OLDUSDT", backfill_done=True)])
    accepted, late = [], []
    poller = KlinePoller(
        lambda: settings,
        FakeGateway(rows=[old_bar]),
        repo,
        clock=lambda: now,
        on_closed_bars=lambda s, b: accepted.append((s, b)),
        on_late_bars=lambda s, b: late.append((s, b)),
    )
    await poller.sync_states(force=True)
    result = await poller.poll_symbol("OLDUSDT", now=now)
    assert result == []
    assert accepted == []
    assert len(late) == 1
    assert poller.missed_bars_total == 1


@pytest.mark.asyncio
async def test_poller_backfill_uses_adhoc_limit241_and_never_callback():
    now = 1_800_000_030_000
    minute = now - now % 60_000
    # 241 rows: 240 closed + 1 running
    rows = [
        bar(minute - (241 - i) * 60_000, 100 + i * 0.01)
        for i in range(241)
    ]
    gateway = FakeGateway(rows=rows)
    repo = FakeRepo(
        [SymbolPollState(symbol="BTCUSDT", tier="COLD", backfill_done=False)]
    )
    callbacks = []
    poller = KlinePoller(
        lambda: make_settings(),
        gateway,
        repo,
        clock=lambda: now,
        on_closed_bars=lambda s, b: callbacks.append((s, b)),
    )
    await poller.sync_states(force=True)
    assert "BTCUSDT" in poller._backfill_queued
    ok = await poller.process_backfill_once()
    assert ok is True
    call = gateway.calls[-1]
    assert call["symbol"] == "BTCUSDT"
    assert call["limit"] == 241
    assert call["bucket"] == "adhoc"
    assert call["priority"] == 4  # Priority.BACKFILL
    stored = repo.upserted["BTCUSDT"]
    assert len(stored) == 240
    assert all(b["open_time"] < minute for b in stored)
    assert callbacks == []
    assert poller.states["BTCUSDT"].backfill_done is True
    assert poller.backfill_count == 1
    assert any(
        u["symbol"] == "BTCUSDT" and u.get("backfill_done") is True
        for u in repo.collector_updates
    )


@pytest.mark.asyncio
async def test_poller_blocked_or_rate_limit_skips_without_crash():
    now = 1_800_000_030_000
    settings = make_settings()

    async def blocked(symbol, interval, limit, kwargs):
        raise BinanceBlockedError(now + 60_000, "418", now)

    repo = FakeRepo([SymbolPollState(symbol="BTCUSDT", backfill_done=True)])
    poller = KlinePoller(
        lambda: settings,
        FakeGateway(handler=blocked),
        repo,
        clock=lambda: now,
    )
    await poller.sync_states(force=True)
    assert await poller.poll_symbol("BTCUSDT", now=now) == []
    state = poller.states["BTCUSDT"]
    assert state.next_due_ms == now + 60_000  # tôn trọng blocked_until
    assert poller._skip_until_ms == now + 60_000
    assert state.in_flight is False


@pytest.mark.asyncio
async def test_reconcile_tiers_respects_slot_limits_and_armed_always_hot():
    settings = make_settings()
    now = 1_800_000_030_000
    repo = FakeRepo()
    states = []
    # 40 symbol đều có metrics hot? repo.get_recent_bars trả [] nên tier COLD;
    # test trực tiếp bằng cách gán state.tier và recent_signals.
    for i in range(40):
        sym = f"SYM{i}USDT"
        states.append(SymbolPollState(symbol=sym, backfill_done=True))
    repo.states = {s.symbol: s for s in states}
    repo.armed = {"SYM0USDT"}
    repo.recent_signals = {"SYM1USDT"}
    gateway = FakeGateway()
    poller = KlinePoller(lambda: settings, gateway, repo, clock=lambda: now)
    await poller.sync_states(force=True)
    # đưa metrics hot cho các symbol còn lại qua cache
    for sym in list(poller.states):
        poller._bars[sym] = [
            {
                "open_time": i * 60_000,
                "close": 100.0 + (i if i >= 75 else 0) * 2.0,
                "quote_volume": 10_000.0 if i >= 75 else 1000.0,
            }
            for i in range(80)
        ]
    changes = poller.reconcile_tiers(now)
    hot = [s for s in poller.states.values() if s.tier == "HOT"]
    warm = [s for s in poller.states.values() if s.tier == "WARM"]
    cold = [s for s in poller.states.values() if s.tier == "COLD"]
    assert len(hot) <= 40  # armed + recent signals + up to max_hot slots
    assert poller.states["SYM0USDT"].tier == "HOT"  # armed/OPEN không bị hạ
    assert poller.states["SYM1USDT"].tier == "HOT"  # recent signal
    assert len(warm) <= 30
    assert len(hot) + len(warm) + len(cold) == 40
    assert changes


def test_live_snapshot_builder():
    from app.binance.ws import MarkPrice
    from app.services.live import build_live_snapshot, symbol_to_dict

    class Row:
        symbol = "BTCUSDT"
        base_asset = "BTC"
        status = "TRADING"
        price_precision = 2
        qty_precision = 3
        onboard_date = 1
        token_source = "spot"
        token_ref = "BTCUSDT"
        chain_id = None
        contract_address = None
        market_cap_usd = 1e9
        circulating_supply = 1e6
        manual_mcap_usd = None
        mcap_source = "binance_spot"
        mcap_price_source = "spot"
        mcap_stale = False
        mcap_updated_at = 2
        qv24_usd = 1000
        price_change_24h_pct = 1.5
        last_price = 100
        in_universe = True
        universe_reason = "core"
        hysteresis_count = 0
        updated_at = 3

    row = Row()
    assert symbol_to_dict(row)["symbol"] == "BTCUSDT"
    live = {
        "BTCUSDT": MarkPrice(
            symbol="BTCUSDT",
            mark=101,
            index=100.5,
            funding_rate=0.0001,
            next_funding_time_ms=9,
            ts_ms=5,
        )
    }
    snapshot = build_live_snapshot([row], live, tiers={"BTCUSDT": "HOT"})
    assert snapshot[0]["price"] == 101
    assert snapshot[0]["mark"] == 101
    assert snapshot[0]["tier"] == "HOT"
    assert snapshot[0]["basis_pct"] == pytest.approx((101 / 100.5 - 1) * 100)
    # không có live → fallback last_price
    snapshot2 = build_live_snapshot([row], {})
    assert snapshot2[0]["price"] == 100
