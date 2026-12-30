"""Daily digest 07:05 VN qua outbox Telegram (P3-C7).

- Tổng hợp ngày VN hôm qua: số signal, tỷ lệ nhãn (DONE), PnL A/B, top 3 coin.
- Không gửi tin rỗng (0 signal); dedupe_key=DAILY:{YYYY-MM-DD} (ngày gửi VN).
"""
from __future__ import annotations

import asyncio
import html
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import Notification
from app.services.stats import (
    DAY_MS,
    VN_OFFSET_MS,
    SignalStatRow,
    load_stats_data,
    summarize_paper,
)

logger = logging.getLogger(__name__)
MAX_TG_MESSAGE_LEN = 4096


def now_ms() -> int:
    return int(time.time() * 1000)


def vn_day_start_ms(ms_value: int) -> int:
    return (int(ms_value) + VN_OFFSET_MS) // DAY_MS * DAY_MS - VN_OFFSET_MS


def vn_date_str(ms_value: int) -> str:
    from datetime import datetime, timezone

    dt = datetime.fromtimestamp((int(ms_value) + VN_OFFSET_MS) / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d")


def _parse_at_vn(at_vn: str) -> tuple[int, int]:
    parts = at_vn.strip().split(":")
    hour = int(parts[0]) if parts else 7
    minute = int(parts[1]) if len(parts) > 1 else 5
    return max(0, min(23, hour)), max(0, min(59, minute))


def digest_due(now_ms_value: int, at_vn: str = "07:05") -> bool:
    hour, minute = _parse_at_vn(at_vn)
    vn_minutes = ((int(now_ms_value) + VN_OFFSET_MS) // 60_000) % 1440
    return vn_minutes >= hour * 60 + minute


def _fmt_pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}%"


def _fmt_signed_pct(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}%"


def _fmt_usd(value: float | None) -> str:
    return "-" if value is None else f"${value:+.2f}"


def format_daily_digest(
    date_label: str,
    summary: dict[str, Any],
    top_coins: list[dict[str, Any]],
    *,
    public_base_url: str = "http://localhost:8080",
) -> str:
    total = int(summary.get("total_signals") or 0)
    if total <= 0:
        raise ValueError("Không gửi daily digest rỗng (0 signal)")
    outcomes = summary.get("outcomes") or {}
    counts = outcomes.get("counts") or {}
    rates = outcomes.get("rates_pct") or {}
    strategies = summary.get("strategies") or {}
    a = strategies.get("A_IMMEDIATE") or {}
    b = strategies.get("B_CONFIRM") or {}
    am = a.get("metrics") or {}
    bm = b.get("metrics") or {}
    skipped = summary.get("skipped") or {}
    lines = [
        f"📊 <b>TỔNG HỢP NGÀY {html.escape(str(date_label))}</b>",
        (
            f"Tín hiệu: <b>{total}</b> | DONE: {outcomes.get('done', 0)} | "
            f"INCOMPLETE: {outcomes.get('incomplete', 0)} (loại khỏi tỷ lệ) | "
            f"PENDING: {outcomes.get('pending', 0)}"
        ),
        (
            "Nhãn (trên DONE): "
            f"XA {counts.get('XA', 0)} ({_fmt_pct(rates.get('XA'))}) · "
            f"BAY_TIEP {counts.get('BAY_TIEP', 0)} ({_fmt_pct(rates.get('BAY_TIEP'))}) · "
            f"VUA_LEN_VUA_XA {counts.get('VUA_LEN_VUA_XA', 0)} ({_fmt_pct(rates.get('VUA_LEN_VUA_XA'))}) · "
            f"DI_NGANG {counts.get('DI_NGANG', 0)} ({_fmt_pct(rates.get('DI_NGANG'))})"
        ),
        (
            f"A_IMMEDIATE: {am.get('closed_count', 0)} lệnh đóng · "
            f"win {_fmt_pct(am.get('win_rate_pct'))} · "
            f"net TB {_fmt_signed_pct(am.get('avg_pnl_pct_net'))} · "
            f"tổng {_fmt_usd(am.get('total_pnl_usd'))}"
        ),
        (
            f"B_CONFIRM: fill {_fmt_pct(b.get('fill_rate_pct'))} "
            f"({b.get('entered', 0)}/{total}) · "
            f"{bm.get('closed_count', 0)} lệnh đóng · "
            f"win {_fmt_pct(bm.get('win_rate_pct'))} · "
            f"net TB {_fmt_signed_pct(bm.get('avg_pnl_pct_net'))} · "
            f"tổng {_fmt_usd(bm.get('total_pnl_usd'))}"
        ),
    ]
    if int(skipped.get("total") or 0) > 0:
        lines.append(
            f"Bỏ qua do chạm cap: A {skipped.get('A_IMMEDIATE', 0)} · "
            f"B {skipped.get('B_CONFIRM', 0)} (không tính vào win rate)"
        )
    if top_coins:
        parts = []
        for idx, coin in enumerate(top_coins[:3], start=1):
            sym = html.escape(str(coin.get("symbol", "")))
            score = coin.get("score")
            score_txt = "-" if score is None else f"{float(score):.0f}"
            parts.append(f"#{idx} {sym} (score {score_txt})")
        lines.append("Top 3 coin: " + " · ".join(parts))
    base = html.escape(public_base_url.rstrip("/"), quote=True)
    lines.append(f'Web: <a href="{base}/stats">{base}/stats</a>')
    text = "\n".join(lines)
    if len(text) > MAX_TG_MESSAGE_LEN:
        text = text[: MAX_TG_MESSAGE_LEN - 3] + "..."
    return text


@dataclass(slots=True)
class DigestNotification:
    dedupe_key: str
    chat_id: str
    text: str
    expires_at: int
    created_at: int


class DigestRepository(Protocol):
    async def exists(self, dedupe_key: str) -> bool: ...

    async def create(self, row: DigestNotification) -> int | None: ...


class SqlDigestRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def exists(self, dedupe_key: str) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(Notification.id).where(
                    Notification.dedupe_key == dedupe_key
                )
            )
            return value is not None

    async def create(self, row: DigestNotification) -> int | None:
        async with self._session_factory() as session:
            notif = Notification(
                dedupe_key=row.dedupe_key,
                kind="DAILY",
                signal_id=None,
                chat_id=row.chat_id,
                text=row.text,
                status="PENDING",
                attempts=0,
                next_attempt_at=None,
                expires_at=row.expires_at,
                created_at=row.created_at,
            )
            session.add(notif)
            try:
                await session.flush()
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            return int(notif.id)


def build_digest_content(
    signals: list[SignalStatRow],
    trades: list[Any],
    skipped: dict[str, int],
    near_miss_failed: list[list[str]],
    settings: Settings,
    *,
    now_ms_value: int,
) -> dict[str, Any] | None:
    if not signals:
        return None
    summary = summarize_paper(
        signals,
        trades,
        settings=settings,
        skipped=skipped,
        near_miss_failed=near_miss_failed,
    )
    yesterday_start = vn_day_start_ms(now_ms_value) - DAY_MS
    date_label = vn_date_str(yesterday_start)
    dedupe_date = vn_date_str(now_ms_value)
    top = sorted(
        signals, key=lambda s: (s.score if s.score is not None else -1.0), reverse=True
    )[:3]
    top_coins = [
        {
            "symbol": s.symbol,
            "score": s.score,
            "chg_5m_pct": s.chg_5m_pct,
            "label": s.label,
        }
        for s in top
    ]
    text = format_daily_digest(
        date_label,
        summary,
        top_coins,
        public_base_url=settings.public_base_url,
    )
    return {
        "dedupe_key": f"DAILY:{dedupe_date}",
        "date": date_label,
        "text": text,
        "summary": summary,
    }


async def enqueue_daily_digest(
    session_factory: async_sessionmaker[AsyncSession] | None,
    settings_provider: Callable[[], Settings],
    *,
    repository: DigestRepository | None = None,
    now_ms_value: int | None = None,
) -> dict[str, Any] | None:
    settings = settings_provider()
    if not settings.tg_daily_digest:
        return None
    chat_id = settings.telegram_chat_id.strip()
    if not chat_id:
        return None
    if session_factory is None and repository is None:
        return None
    repo = repository or SqlDigestRepository(session_factory)  # type: ignore[arg-type]
    now = now_ms_value if now_ms_value is not None else now_ms()
    day_start = vn_day_start_ms(now)
    from_ms = day_start - DAY_MS
    to_ms = day_start - 1
    data = await load_stats_data(
        session_factory, from_ms=from_ms, to_ms=to_ms
    )
    content = build_digest_content(
        data.signals,
        data.trades,
        data.skipped,
        data.near_miss_failed,
        settings,
        now_ms_value=now,
    )
    if content is None:
        return None
    dedupe_key = content["dedupe_key"]
    if await repo.exists(dedupe_key):
        return None
    notif_id = await repo.create(
        DigestNotification(
            dedupe_key=dedupe_key,
            chat_id=chat_id,
            text=content["text"],
            expires_at=now + settings.tg_alert_ttl_sec * 1000,
            created_at=now,
        )
    )
    if notif_id is None:
        return None
    return {
        "id": notif_id,
        "dedupe_key": dedupe_key,
        "date": content["date"],
    }


async def daily_digest_loop(
    settings_provider: Callable[[], Settings],
    session_factory: async_sessionmaker[AsyncSession],
    stop_event: asyncio.Event,
    *,
    clock: Callable[[], int] | None = None,
) -> None:
    clock_fn = clock or now_ms
    last_attempt_ms = 0
    while not stop_event.is_set():
        try:
            settings = settings_provider()
            now = clock_fn()
            if (
                settings.tg_daily_digest
                and digest_due(now, settings.tg_daily_at_vn)
                and now - last_attempt_ms >= 10 * 60_000
            ):
                last_attempt_ms = now
                await enqueue_daily_digest(
                    session_factory, settings_provider, now_ms_value=now
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Daily digest loop error", extra={"job": "daily_digest"}
            )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30.0)
        except asyncio.TimeoutError:
            pass
