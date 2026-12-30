"""Thống kê outcome & paper A/B (P3-C).

- Hàm thuần tách riêng để test không cần DB: compute_trade_metrics,
  label_distribution, summarize_paper, breakdown, near_miss_stats.
- Mẫu số: win rate/expectancy/PF/DD chỉ trên trade CLOSED; EXPIRED/CANCELLED
  báo cáo riêng; INCOMPLETE loại khỏi tỷ lệ nhãn; B chưa vào = 0 trong
  expectancy theo signal; skipped từ paper_skips báo cáo riêng.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import PaperSkip, PaperTrade, Signal, SignalNearMiss
from app.services.paper import (
    STRATEGY_A,
    STRATEGY_B,
    PaperTradeState,
    compute_slippage_sensitivity,
)

VN_OFFSET_MS = 7 * 3_600_000
DAY_MS = 86_400_000
LABELS = ("XA", "BAY_TIEP", "VUA_LEN_VUA_XA", "DI_NGANG")
BREAKDOWN_DIMS = ("hour", "mcap", "score", "vol_ratio", "taker", "funding")


@dataclass(slots=True)
class SignalStatRow:
    id: int
    symbol: str
    trigger_time: int
    market_cap_usd: float | None
    score: float | None
    vol_ratio_5m: float | None
    taker_buy_5m: float | None
    funding_rate: float | None
    basis_pct: float | None
    chg_5m_pct: float | None
    outcome_status: str
    label: str | None


@dataclass(slots=True)
class TradeStatRow:
    id: int | None
    signal_id: int
    strategy: str
    status: str
    exit_reason: str | None
    opened_at: int | None
    closed_at: int | None
    entry_ref_price: float | None
    exit_ref_price: float | None
    pnl_pct_gross: float | None
    pnl_pct_net: float | None
    pnl_usd: float | None
    fees_usd: float | None
    funding_usd: float | None
    mfe_pct: float | None
    mae_pct: float | None
    notional_usd: float = 100.0
    slippage_usd: float | None = None
    entry_price: float | None = None
    exit_price: float | None = None
    symbol: str = ""


@dataclass(slots=True)
class StatsData:
    signals: list[SignalStatRow]
    trades: list[TradeStatRow]
    skipped: dict[str, int]
    near_miss_failed: list[list[str]]

    @property
    def skipped_total(self) -> int:
        return sum(self.skipped.values())


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return float(ordered[mid])
    return (float(ordered[mid - 1]) + float(ordered[mid])) / 2.0


def _empty_status_counts() -> dict[str, int]:
    return {
        "ARMED": 0,
        "OPEN": 0,
        "CLOSED": 0,
        "EXPIRED": 0,
        "CANCELLED": 0,
    }


def count_statuses(trades: Sequence[TradeStatRow]) -> dict[str, int]:
    counts = _empty_status_counts()
    for t in trades:
        if t.status in counts:
            counts[t.status] += 1
    return counts


def compute_trade_metrics(trades: Sequence[TradeStatRow]) -> dict[str, Any]:
    """KPI chỉ trên trade CLOSED (có PnL); EXPIRED/CANCELLED bị loại."""
    closed = sorted(
        (
            t
            for t in trades
            if t.status == "CLOSED" and t.pnl_pct_net is not None
        ),
        key=lambda t: (t.closed_at or 0, t.id or 0),
    )
    count = len(closed)
    if count == 0:
        return {
            "closed_count": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
            "avg_pnl_pct_net": None,
            "median_pnl_pct_net": None,
            "expectancy_pct": None,
            "profit_factor": None,
            "total_pnl_usd": 0.0,
            "gross_profit_usd": 0.0,
            "gross_loss_usd": 0.0,
            "max_loss_streak": 0,
            "max_drawdown_usd": 0.0,
            "max_drawdown_pct": 0.0,
            "avg_mfe_pct": None,
            "avg_mae_pct": None,
            "exit_reasons": {"TP": 0, "SL": 0, "TIME": 0},
        }
    nets = [float(t.pnl_pct_net or 0.0) for t in closed]
    usd_values = [float(t.pnl_usd or 0.0) for t in closed]
    wins = sum(1 for v in nets if v > 0)
    losses = sum(1 for v in nets if v < 0)
    gross_profit = sum(v for v in usd_values if v > 0)
    gross_loss = abs(sum(v for v in usd_values if v < 0))
    profit_factor = (
        gross_profit / gross_loss if gross_loss > 0 else None
    )
    streak = 0
    max_streak = 0
    equity = 0.0
    peak = 0.0
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    for v in usd_values:
        if v < 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0
        equity += v
        peak = max(peak, equity)
        dd = peak - equity
        if dd > max_dd_usd:
            max_dd_usd = dd
        if peak > 0:
            max_dd_pct = max(max_dd_pct, dd / peak * 100.0)
    exit_reasons = {"TP": 0, "SL": 0, "TIME": 0}
    for t in closed:
        if t.exit_reason in exit_reasons:
            exit_reasons[t.exit_reason] += 1
    mfes = [float(t.mfe_pct) for t in closed if t.mfe_pct is not None]
    maes = [float(t.mae_pct) for t in closed if t.mae_pct is not None]
    avg_net = sum(nets) / count
    return {
        "closed_count": count,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": wins / count * 100.0,
        "avg_pnl_pct_net": avg_net,
        "median_pnl_pct_net": _median(nets),
        "expectancy_pct": avg_net,
        "profit_factor": profit_factor,
        "total_pnl_usd": sum(usd_values),
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "max_loss_streak": max_streak,
        "max_drawdown_usd": max_dd_usd,
        "max_drawdown_pct": max_dd_pct,
        "avg_mfe_pct": (sum(mfes) / len(mfes)) if mfes else None,
        "avg_mae_pct": (sum(maes) / len(maes)) if maes else None,
        "exit_reasons": exit_reasons,
    }


def label_distribution(signals: Sequence[SignalStatRow]) -> dict[str, Any]:
    """Tỷ lệ nhãn chỉ trên DONE; INCOMPLETE/PENDING báo cáo riêng."""
    counts = {label: 0 for label in LABELS}
    status_counts = {"PENDING": 0, "DONE": 0, "INCOMPLETE": 0}
    for s in signals:
        if s.outcome_status in status_counts:
            status_counts[s.outcome_status] += 1
        if s.outcome_status == "DONE" and s.label in counts:
            counts[s.label] += 1
    done = status_counts["DONE"]
    rates: dict[str, float | None] = {
        label: (counts[label] / done * 100.0 if done > 0 else None)
        for label in LABELS
    }
    dump_rate = (
        (counts["XA"] + counts["VUA_LEN_VUA_XA"]) / done * 100.0
        if done > 0
        else None
    )
    return {
        "total_signals": len(signals),
        "done": done,
        "incomplete": status_counts["INCOMPLETE"],
        "pending": status_counts["PENDING"],
        "denominator": done,
        "counts": counts,
        "rates_pct": rates,
        "dump_rate_pct": dump_rate,
        "note": "INCOMPLETE/PENDING bị loại khỏi mẫu số tỷ lệ nhãn",
    }


def _slippage_rows(
    trades: Sequence[TradeStatRow], settings: Settings
) -> list[dict[str, Any]]:
    rates = (0.0010, 0.0025, 0.0050)
    acc: dict[float, list[dict[str, Any]]] = {r: [] for r in rates}
    for t in trades:
        if t.status != "CLOSED":
            continue
        if t.entry_ref_price is None or t.exit_ref_price is None:
            continue
        state = PaperTradeState(
            signal_id=t.signal_id,
            strategy=t.strategy,
            symbol=t.symbol,
            status="CLOSED",
            entry_ref_price=t.entry_ref_price,
            exit_ref_price=t.exit_ref_price,
            funding_usd=t.funding_usd or 0.0,
            notional_usd=t.notional_usd,
        )
        rows = compute_slippage_sensitivity(
            state, settings=settings, slippage_rates=rates
        )
        for row in rows:
            acc[float(row["slippage_rate"])].append(row)
    out: list[dict[str, Any]] = []
    for r in rates:
        rows = acc[r]
        if not rows:
            out.append(
                {
                    "slippage_rate": r,
                    "slippage_pct": r * 100.0,
                    "trades": 0,
                    "avg_pnl_pct_net": None,
                    "total_pnl_usd": None,
                    "approximate": True,
                }
            )
            continue
        avg_net = sum(float(x["pnl_pct_net"]) for x in rows) / len(rows)
        total_usd = sum(float(x["pnl_usd"]) for x in rows)
        out.append(
            {
                "slippage_rate": r,
                "slippage_pct": r * 100.0,
                "trades": len(rows),
                "avg_pnl_pct_net": avg_net,
                "total_pnl_usd": total_usd,
                "approximate": True,
            }
        )
    return out


def summarize_paper(
    signals: Sequence[SignalStatRow],
    trades: Sequence[TradeStatRow],
    *,
    settings: Settings,
    skipped: dict[str, int] | None = None,
    near_miss_failed: Sequence[Sequence[str]] | None = None,
    strategies_filter: Sequence[str] | None = None,
) -> dict[str, Any]:
    skipped = dict(skipped or {})
    total_signals = len(signals)
    selected = (
        tuple(strategies_filter)
        if strategies_filter
        else (STRATEGY_A, STRATEGY_B)
    )
    strategy_summaries: dict[str, Any] = {}
    slippage: dict[str, Any] = {}
    for strategy in selected:
        strat_trades = [t for t in trades if t.strategy == strategy]
        metrics = compute_trade_metrics(strat_trades)
        entered = sum(
            1
            for t in strat_trades
            if t.opened_at is not None or t.status in ("OPEN", "CLOSED")
        )
        fill_rate = (
            entered / total_signals * 100.0 if total_signals > 0 else None
        )
        expectancy_per_signal = (
            metrics["total_pnl_usd"] / total_signals
            if total_signals > 0
            else None
        )
        strategy_summaries[strategy] = {
            "status_counts": count_statuses(strat_trades),
            "metrics": metrics,
            "entered": entered,
            "fill_rate_pct": fill_rate,
            "expectancy_per_signal_usd": expectancy_per_signal,
            "skipped": int(skipped.get(strategy, 0)),
        }
        slippage[strategy] = _slippage_rows(strat_trades, settings)
    return {
        "total_signals": total_signals,
        "strategies": strategy_summaries,
        "skipped": {
            "A_IMMEDIATE": int(skipped.get(STRATEGY_A, 0)),
            "B_CONFIRM": int(skipped.get(STRATEGY_B, 0)),
            "total": sum(int(v) for v in skipped.values()),
        },
        "outcomes": label_distribution(signals),
        "slippage_sensitivity": slippage,
        "near_misses": near_miss_stats(near_miss_failed or []),
    }


def near_miss_stats(failed_lists: Sequence[Sequence[str]]) -> dict[str, Any]:
    by_condition: dict[str, int] = {}
    for failed in failed_lists:
        for cond in set(failed or []):
            by_condition[cond] = by_condition.get(cond, 0) + 1
    ordered = dict(
        sorted(by_condition.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return {"total": len(failed_lists), "by_condition": ordered}


def _bucket_hour(sig: SignalStatRow) -> str:
    hour = ((int(sig.trigger_time) + VN_OFFSET_MS) // 3_600_000) % 24
    return f"{hour:02d}:00"


def _bucket_mcap(sig: SignalStatRow) -> str:
    v = sig.market_cap_usd
    if v is None:
        return "unknown"
    if v < 1_000_000:
        return "<1M"
    if v < 10_000_000:
        return "1-10M"
    if v < 50_000_000:
        return "10-50M"
    if v < 200_000_000:
        return "50-200M"
    if v < 500_000_000:
        return "200-500M"
    return ">500M"


def _bucket_score(sig: SignalStatRow) -> str:
    v = sig.score
    if v is None:
        return "unknown"
    if v < 20:
        return "0-20"
    if v < 40:
        return "20-40"
    if v < 60:
        return "40-60"
    if v < 80:
        return "60-80"
    return "80-100"


def _bucket_vol(sig: SignalStatRow) -> str:
    v = sig.vol_ratio_5m
    if v is None:
        return "unknown"
    if v < 5:
        return "<5x"
    if v < 10:
        return "5-10x"
    if v < 20:
        return "10-20x"
    if v < 50:
        return "20-50x"
    return ">=50x"


def _bucket_taker(sig: SignalStatRow) -> str:
    v = sig.taker_buy_5m
    if v is None:
        return "unknown"
    if v < 0.55:
        return "<55%"
    if v < 0.65:
        return "55-65%"
    if v < 0.75:
        return "65-75%"
    if v < 0.85:
        return "75-85%"
    return ">=85%"


def _bucket_funding(sig: SignalStatRow) -> str:
    v = sig.funding_rate
    if v is None:
        return "unknown"
    pct = float(v) * 100.0
    if pct < -0.2:
        return "<-0.2%"
    if pct < 0:
        return "-0.2..0%"
    if pct < 0.05:
        return "0..0.05%"
    if pct < 0.1:
        return "0.05..0.1%"
    return ">=0.1%"


_BUCKET_FUNCS = {
    "hour": _bucket_hour,
    "mcap": _bucket_mcap,
    "score": _bucket_score,
    "vol_ratio": _bucket_vol,
    "taker": _bucket_taker,
    "funding": _bucket_funding,
}

_BUCKET_ORDER = {
    "hour": [f"{h:02d}:00" for h in range(24)],
    "mcap": ["<1M", "1-10M", "10-50M", "50-200M", "200-500M", ">500M", "unknown"],
    "score": ["0-20", "20-40", "40-60", "60-80", "80-100", "unknown"],
    "vol_ratio": ["<5x", "5-10x", "10-20x", "20-50x", ">=50x", "unknown"],
    "taker": ["<55%", "55-65%", "65-75%", "75-85%", ">=85%", "unknown"],
    "funding": ["<-0.2%", "-0.2..0%", "0..0.05%", "0.05..0.1%", ">=0.1%", "unknown"],
}


def breakdown(
    signals: Sequence[SignalStatRow],
    trades: Sequence[TradeStatRow],
    dims: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    trades_by_signal: dict[int, list[TradeStatRow]] = {}
    for t in trades:
        trades_by_signal.setdefault(t.signal_id, []).append(t)
    for dim in dims:
        func = _BUCKET_FUNCS.get(dim)
        if func is None:
            continue
        groups: dict[str, list[SignalStatRow]] = {}
        for sig in signals:
            groups.setdefault(func(sig), []).append(sig)
        order = _BUCKET_ORDER.get(dim, [])
        keys = [k for k in order if k in groups] + sorted(
            k for k in groups if k not in order
        )
        rows: list[dict[str, Any]] = []
        for key in keys:
            bucket_signals = groups[key]
            ids = {s.id for s in bucket_signals}
            bucket_trades = [
                t for t in trades if t.signal_id in ids
            ]
            strategies: dict[str, Any] = {}
            for strategy in (STRATEGY_A, STRATEGY_B):
                strat = [t for t in bucket_trades if t.strategy == strategy]
                m = compute_trade_metrics(strat)
                strategies[strategy] = {
                    "closed_count": m["closed_count"],
                    "win_rate_pct": m["win_rate_pct"],
                    "avg_pnl_pct_net": m["avg_pnl_pct_net"],
                    "total_pnl_usd": m["total_pnl_usd"],
                }
            rows.append(
                {
                    "bucket": key,
                    "signals": len(bucket_signals),
                    "outcomes": label_distribution(bucket_signals),
                    "strategies": strategies,
                }
            )
        result[dim] = rows
    return result


async def load_stats_data(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    from_ms: int | None = None,
    to_ms: int | None = None,
    symbol: str | None = None,
) -> StatsData:
    if session_factory is None:
        return StatsData([], [], {}, [])
    signal_conditions = []
    if from_ms is not None:
        signal_conditions.append(Signal.trigger_time >= from_ms)
    if to_ms is not None:
        signal_conditions.append(Signal.trigger_time <= to_ms)
    if symbol:
        signal_conditions.append(Signal.symbol == symbol.upper())
    async with session_factory() as session:
        sig_rows = (
            await session.execute(
                select(Signal)
                .where(*signal_conditions)
                .order_by(Signal.trigger_time.asc(), Signal.id.asc())
            )
        ).scalars().all()
        trade_rows = (
            await session.execute(
                select(PaperTrade, Signal)
                .join(Signal, PaperTrade.signal_id == Signal.id)
                .where(*signal_conditions)
                .order_by(PaperTrade.id.asc())
            )
        ).all()
        skip_rows = (
            await session.execute(
                select(PaperSkip.strategy, Signal.id)
                .join(Signal, PaperSkip.signal_id == Signal.id)
                .where(*signal_conditions)
            )
        ).all()
        nm_stmt = select(SignalNearMiss.failed_conditions)
        nm_conds = []
        if from_ms is not None:
            nm_conds.append(SignalNearMiss.trigger_time >= from_ms)
        if to_ms is not None:
            nm_conds.append(SignalNearMiss.trigger_time <= to_ms)
        if symbol:
            nm_conds.append(SignalNearMiss.symbol == symbol.upper())
        if nm_conds:
            nm_stmt = nm_stmt.where(*nm_conds)
        nm_rows = (await session.execute(nm_stmt)).scalars().all()
    signals = [
        SignalStatRow(
            id=int(r.id),
            symbol=r.symbol,
            trigger_time=int(r.trigger_time),
            market_cap_usd=r.market_cap_usd,
            score=r.score,
            vol_ratio_5m=r.vol_ratio_5m,
            taker_buy_5m=r.taker_buy_5m,
            funding_rate=r.funding_rate,
            basis_pct=r.basis_pct,
            chg_5m_pct=r.chg_5m_pct,
            outcome_status=str(r.outcome_status),
            label=str(r.label) if r.label is not None else None,
        )
        for r in sig_rows
    ]
    trades = [
        TradeStatRow(
            id=int(t.id),
            signal_id=int(t.signal_id),
            strategy=str(t.strategy),
            symbol=t.symbol,
            status=str(t.status),
            exit_reason=str(t.exit_reason) if t.exit_reason is not None else None,
            opened_at=t.opened_at,
            closed_at=t.closed_at,
            entry_ref_price=t.entry_ref_price,
            exit_ref_price=t.exit_ref_price,
            pnl_pct_gross=t.pnl_pct_gross,
            pnl_pct_net=t.pnl_pct_net,
            pnl_usd=t.pnl_usd,
            fees_usd=t.fees_usd,
            funding_usd=t.funding_usd,
            mfe_pct=t.mfe_pct,
            mae_pct=t.mae_pct,
            notional_usd=float(t.notional_usd or 0.0),
            slippage_usd=t.slippage_usd,
            entry_price=t.entry_price,
            exit_price=t.exit_price,
        )
        for t, _sig in trade_rows
    ]
    skipped: dict[str, int] = {}
    for strategy, _sid in skip_rows:
        key = str(strategy)
        skipped[key] = skipped.get(key, 0) + 1
    near_miss_failed = [
        list(f) for f in nm_rows if isinstance(f, list)
    ]
    return StatsData(signals, trades, skipped, near_miss_failed)


async def get_paper_summary(
    session_factory: async_sessionmaker[AsyncSession] | None,
    settings: Settings,
    *,
    from_ms: int | None = None,
    to_ms: int | None = None,
    strategy: str | None = None,
    symbol: str | None = None,
) -> dict[str, Any]:
    data = await load_stats_data(
        session_factory, from_ms=from_ms, to_ms=to_ms, symbol=symbol
    )
    strategies = None
    if strategy:
        key = strategy.upper()
        if key in (STRATEGY_A, STRATEGY_B):
            strategies = [key]
    return summarize_paper(
        data.signals,
        data.trades,
        settings=settings,
        skipped=data.skipped,
        near_miss_failed=data.near_miss_failed,
        strategies_filter=strategies,
    )


async def get_breakdown(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    dims: Sequence[str],
    from_ms: int | None = None,
    to_ms: int | None = None,
    symbol: str | None = None,
) -> dict[str, Any]:
    data = await load_stats_data(
        session_factory, from_ms=from_ms, to_ms=to_ms, symbol=symbol
    )
    valid_dims = [d for d in dims if d in BREAKDOWN_DIMS]
    return {
        "dimensions": breakdown(data.signals, data.trades, valid_dims),
        "total_signals": len(data.signals),
        "dims": valid_dims,
    }
