"""Telegram outbox + format tin (P2-C).

- HTML parse mode, escape mọi nội dung; ≤4096 ký tự; không gửi tin rỗng.
- Outbox worker tuần tự ≤ 1 msg/s/chat; dedupe_key unique; TTL expires_at →
  EXPIRED (không gửi muộn); 429 đọc retry_after; retry tối đa 3 lần.
- Chọn tin PENDING còn hạn theo score giảm dần (backlog), không hồi tố signal tương lai.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.logging_config import redact_text
from app.models import Notification, Signal

logger = logging.getLogger(__name__)

MAX_TG_MESSAGE_LEN = 4096
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SEC = (2, 5, 10)


def now_ms() -> int:
    return int(time.time() * 1000)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _fmt_price(value: float | None) -> str:
    if value is None:
        return "-"
    abs_v = abs(value)
    if abs_v >= 1000:
        return f"{value:,.2f}"
    if abs_v >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    if abs_v >= 0.01:
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def _fmt_usd(value: float | None) -> str:
    if value is None:
        return "-"
    if abs(value) >= 1_000_000_000:
        return f"${value / 1_000_000_000:.2f}B"
    if abs(value) >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if abs(value) >= 1_000:
        return f"${value / 1_000:.1f}k"
    return f"${value:.2f}"


def _fmt_pct_points(value: float | None, signed: bool = True) -> str:
    if value is None:
        return "-"
    fmt = "{:+.2f}%" if signed else "{:.2f}%"
    return fmt.format(value)


def format_pump_message(
    signal: Any,
    *,
    public_base_url: str = "http://localhost:8080",
) -> str:
    """Format tin PUMP HTML theo mẫu §5.4; escape symbol/nội dung."""
    symbol_raw = str(_get(signal, "symbol", "") or "").strip()
    if not symbol_raw:
        raise ValueError("symbol rỗng: không tạo tin rỗng")
    symbol = html.escape(symbol_raw)
    signal_id = _get(signal, "signal_id", None)
    header_id = f" #{int(signal_id)}" if signal_id is not None else ""
    price = _fmt_price(_get(signal, "trigger_price", _get(signal, "price", None)))
    chg5 = _get(signal, "chg_5m_pct", None)
    chg15 = _get(signal, "chg_15m_pct", None)
    chg1h = _get(signal, "chg_1h_pct", None)
    qv5m = _get(signal, "qv_5m", None)
    vol_ratio = _get(signal, "vol_ratio_5m", None)
    taker5 = _get(signal, "taker_buy_5m", None)
    score = _get(signal, "score", None)
    mcap = _get(signal, "market_cap_usd", None)
    qv24 = _get(signal, "qv24_usd", None)
    funding = _get(signal, "funding_rate", None)
    basis = _get(signal, "basis_pct", None)
    leg_duration = _get(signal, "leg_duration_min", None)
    leg_gain = _get(signal, "leg_gain_pct", None)
    flags = _get(signal, "flags", None) or {}

    taker_pct = "-" if taker5 is None else f"{float(taker5) * 100:.0f}%"
    vol_part = "-" if vol_ratio is None else f"{float(vol_ratio):.1f}× nền 60'"
    fund_str = "-"
    if funding is not None:
        fund_str = f"{float(funding) * 100:+.3f}%"
    basis_str = "-" if basis is None else f"{float(basis):+.2f}%"
    leg_line = ""
    if leg_duration is not None:
        gain = "-" if leg_gain is None else f"{float(leg_gain):+.1f}%"
        leg_line = f"Leg: {int(round(float(leg_duration)))}'/120' | từ nền {gain}\n"

    lines = [
        f"🚨 <b>PUMP SIGNAL{header_id} — {symbol}</b>",
        f"Giá: {price} | 5m {_fmt_pct_points(chg5)} | 15m {_fmt_pct_points(chg15)} | 1h {_fmt_pct_points(chg1h)}",
        f"KL 5m: {_fmt_usd(qv5m)} ({vol_part}) | Taker-buy 5m: {taker_pct}",
        f"Score {int(round(float(score))) if score is not None else '-'}/100 | MCap {_fmt_usd(mcap)} | QV24 {_fmt_usd(qv24)}",
        f"Funding {fund_str} | Basis {basis_str}",
    ]
    if leg_line:
        lines.append(leg_line.rstrip("\n"))
    warnings: list[str] = []
    if flags.get("funding_neg"):
        warnings.append("⚠️ Funding âm/perp discount: short đang đông, dễ squeeze.")
    if flags.get("extended"):
        warnings.append("⚠️ Đã bay xa (extended), rủi ro cao.")
    if flags.get("mcap_unknown"):
        warnings.append("⚠️ Chưa có market cap (unknown).")
    if not warnings:
        warnings.append("⚠️ Chưa thấy dấu hiệu xả; tự canh đỉnh/phân phối.")
    lines.extend(warnings)
    base = html.escape(public_base_url.rstrip("/"), quote=True)
    symbol_url = html.escape(symbol_raw, quote=True)
    lines.append(f'Web: <a href="{base}/?symbol={symbol_url}">{base}/?symbol={symbol_url}</a>')
    binance_url = f"https://www.binance.com/vi/futures/{symbol_url}"
    lines.append(f'Binance: <a href="{binance_url}">{binance_url}</a>')
    text = "\n".join(lines)
    if len(text) > MAX_TG_MESSAGE_LEN:
        text = text[: MAX_TG_MESSAGE_LEN - 3] + "..."
    return text


def format_dump_confirm_message(
    symbol: str,
    *,
    signal_id: int | None = None,
    entry_ref_price: float,
    peak_ref_price: float,
    drawdown_pct: float,
    taker_buy_3m: float | None,
    public_base_url: str = "http://localhost:8080",
) -> str:
    """Format tin DUMP_CONFIRM khi paper B vào lệnh (dedupe DUMP_CONFIRM:{signal_id})."""
    symbol_raw = str(symbol or "").strip()
    if not symbol_raw:
        raise ValueError("symbol rỗng: không tạo tin rỗng")
    sym = html.escape(symbol_raw)
    header_id = f" #{int(signal_id)}" if signal_id is not None else ""
    taker = "-" if taker_buy_3m is None else f"{float(taker_buy_3m) * 100:.0f}%"
    lines = [
        f"📉 <b>DUMP CONFIRM{header_id} — {sym}</b>",
        f"Giá xác nhận: {_fmt_price(entry_ref_price)} | Đỉnh tham chiếu: {_fmt_price(peak_ref_price)}",
        f"Giảm từ đỉnh: {float(drawdown_pct):+.2f}% | Taker-buy 3m: {taker}",
        "Paper B (mô phỏng): short tại close xác nhận ± slippage; stop = đỉnh × 1.005, TP −5%; tối đa 120' từ tín hiệu.",
    ]
    base = html.escape(public_base_url.rstrip("/"), quote=True)
    sym_url = html.escape(symbol_raw, quote=True)
    lines.append(f'Web: <a href="{base}/?symbol={sym_url}">{base}/?symbol={sym_url}</a>')
    text = "\n".join(lines)
    if len(text) > MAX_TG_MESSAGE_LEN:
        text = text[: MAX_TG_MESSAGE_LEN - 3] + "..."
    return text


def format_test_message(text: str = "Pump-Short Radar test message (HTML OK ✅)") -> str:
    safe = html.escape(text.strip()) if text and text.strip() else "Pump-Short Radar test ✅"
    return safe[:MAX_TG_MESSAGE_LEN]


@dataclass(slots=True)
class TelegramSendResult:
    ok: bool
    status_code: int | None = None
    retry_after_s: int | None = None
    error: str | None = None


class TelegramClient:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._transport = transport

    async def send_message(self, chat_id: str, text: str) -> TelegramSendResult:
        settings = self._settings_provider()
        token = settings.telegram_bot_token.strip()
        if not token:
            return TelegramSendResult(ok=False, error="missing_bot_token")
        if not chat_id.strip():
            return TelegramSendResult(ok=False, error="missing_chat_id")
        if not text.strip():
            return TelegramSendResult(ok=False, error="empty_message")
        base = settings.telegram_api_base_url.rstrip("/")
        url = f"{base}/bot{token}/sendMessage"
        kwargs: dict[str, Any] = {
            "timeout": settings.connectivity_timeout_sec,
            "follow_redirects": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        try:
            async with httpx.AsyncClient(**kwargs) as client:
                response = await client.post(
                    url,
                    json={
                        "chat_id": chat_id,
                        "text": text,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                )
            try:
                data = response.json()
            except ValueError:
                data = {}
            if response.status_code == 200 and isinstance(data, dict) and data.get("ok") is True:
                return TelegramSendResult(ok=True, status_code=200)
            retry_after = None
            if isinstance(data, dict):
                params = data.get("parameters")
                if isinstance(params, dict) and params.get("retry_after") is not None:
                    try:
                        retry_after = int(params["retry_after"])
                    except (TypeError, ValueError):
                        retry_after = None
            if retry_after is None and response.headers.get("retry-after"):
                try:
                    retry_after = int(float(response.headers["retry-after"]))
                except (TypeError, ValueError):
                    retry_after = None
            desc = data.get("description") if isinstance(data, dict) else None
            err = redact_text(f"HTTP {response.status_code}: {desc or response.text[:200]}")
            return TelegramSendResult(
                ok=False,
                status_code=response.status_code,
                retry_after_s=retry_after,
                error=err[:500],
            )
        except Exception as exc:
            return TelegramSendResult(
                ok=False,
                error=redact_text(f"{type(exc).__name__}: {str(exc)[:200]}"),
            )


@dataclass(slots=True)
class NotificationView:
    id: int
    dedupe_key: str
    kind: str
    signal_id: int | None
    chat_id: str
    text: str
    status: str
    attempts: int
    next_attempt_at: int | None
    expires_at: int | None
    created_at: int
    score: float = 0.0
    error: str | None = None


class OutboxRepository(Protocol):
    async def expire_overdue(self, now: int) -> int: ...

    async def fetch_due(self, now: int, limit: int = 50) -> list[NotificationView]: ...

    async def update_status(
        self,
        notification_id: int,
        *,
        status: str,
        attempts: int,
        sent_at: int | None = None,
        next_attempt_at: int | None = None,
        error: str | None = None,
        signal_id: int | None = None,
        signal_status: str | None = None,
    ) -> None: ...


class SqlOutboxRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def expire_overdue(self, now: int) -> int:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Notification).where(
                        Notification.status == "PENDING",
                        Notification.expires_at.is_not(None),
                        Notification.expires_at < now,
                    )
                )
            ).scalars().all()
            for row in rows:
                row.status = "EXPIRED"  # type: ignore[assignment]
                row.error = "expired"
                if row.kind == "PUMP" and row.signal_id is not None:
                    sig = await session.get(Signal, row.signal_id)
                    if sig is not None:
                        sig.alert_status = "SUPPRESSED_STALE"  # type: ignore[assignment]
            if rows:
                await session.commit()
            return len(rows)

    async def fetch_due(self, now: int, limit: int = 50) -> list[NotificationView]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Notification, Signal.score)
                    .outerjoin(Signal, Notification.signal_id == Signal.id)
                    .where(
                        Notification.status == "PENDING",
                        or_(
                            Notification.next_attempt_at.is_(None),
                            Notification.next_attempt_at <= now,
                        ),
                    )
                    .order_by(
                        func.coalesce(Signal.score, 0).desc(),
                        Notification.created_at.asc(),
                        Notification.id.asc(),
                    )
                    .limit(limit)
                )
            ).all()
            return [
                NotificationView(
                    id=int(n.id),
                    dedupe_key=n.dedupe_key,
                    kind=str(n.kind),
                    signal_id=n.signal_id,
                    chat_id=n.chat_id,
                    text=n.text,
                    status=str(n.status),
                    attempts=int(n.attempts or 0),
                    next_attempt_at=n.next_attempt_at,
                    expires_at=n.expires_at,
                    created_at=n.created_at,
                    score=float(score or 0.0),
                )
                for n, score in rows
            ]

    async def update_status(
        self,
        notification_id: int,
        *,
        status: str,
        attempts: int,
        sent_at: int | None = None,
        next_attempt_at: int | None = None,
        error: str | None = None,
        signal_id: int | None = None,
        signal_status: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            row = await session.get(Notification, notification_id)
            if row is not None:
                row.status = status  # type: ignore[assignment]
                row.attempts = attempts
                if sent_at is not None:
                    row.sent_at = sent_at
                row.next_attempt_at = next_attempt_at
                row.error = error
            if signal_id is not None and signal_status is not None:
                sig = await session.get(Signal, signal_id)
                if sig is not None:
                    sig.alert_status = signal_status  # type: ignore[assignment]
            await session.commit()


class TelegramOutbox:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        repository: OutboxRepository | None = None,
        client: TelegramClient | None = None,
        clock: Callable[[], int] | None = None,
        sleep: Callable[[float], Any] | None = None,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self._settings_provider = settings_provider
        if repository is None:
            if session_factory is None:
                raise ValueError("Cần session_factory hoặc repository")
            repository = SqlOutboxRepository(session_factory)
        self._repo = repository
        self._client = client or TelegramClient(settings_provider)
        self._clock = clock or now_ms
        self._sleep = sleep or asyncio.sleep
        self._max_attempts = max_attempts
        self._last_chat_sent_ms: dict[str, int] = {}
        self.sent_count = 0
        self.expired_count = 0
        self.failed_count = 0

    async def process_once(self, *, now_ms_value: int | None = None) -> bool:
        """Xử lý tối đa 1 message đến hạn; trả True nếu có gửi/đổi trạng thái."""
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        min_interval_ms = int(1000 / max(0.1, settings.tg_max_msg_per_sec))

        expired = await self._repo.expire_overdue(now)
        if expired:
            self.expired_count += expired
            return True

        rows = await self._repo.fetch_due(now, limit=50)
        if not rows:
            return False
        row: NotificationView | None = None
        for candidate in rows:
            if candidate.expires_at is not None and candidate.expires_at < now:
                continue
            last_sent = self._last_chat_sent_ms.get(candidate.chat_id)
            if last_sent is not None and now - last_sent < min_interval_ms:
                continue
            row = candidate
            break
        if row is None:
            return False

        if not (row.text or "").strip():
            attempts = row.attempts + 1
            await self._repo.update_status(
                row.id,
                status="FAILED",
                attempts=attempts,
                error="empty_message",
                signal_id=row.signal_id if row.kind == "PUMP" else None,
                signal_status="FAILED" if row.kind == "PUMP" else None,
            )
            self.failed_count += 1
            return True

        result = await self._client.send_message(row.chat_id, row.text)
        attempts = row.attempts + 1
        if result.ok:
            await self._repo.update_status(
                row.id,
                status="SENT",
                attempts=attempts,
                sent_at=now,
                next_attempt_at=None,
                error=None,
                signal_id=row.signal_id if row.kind == "PUMP" else None,
                signal_status="SENT" if row.kind == "PUMP" else None,
            )
            self._last_chat_sent_ms[row.chat_id] = now
            self.sent_count += 1
            return True

        error = (result.error or "send_failed")[:500]
        if attempts >= self._max_attempts:
            await self._repo.update_status(
                row.id,
                status="FAILED",
                attempts=attempts,
                error=error,
                signal_id=row.signal_id if row.kind == "PUMP" else None,
                signal_status="FAILED" if row.kind == "PUMP" else None,
            )
            self.failed_count += 1
            return True
        if result.status_code == 429 and result.retry_after_s:
            delay_s = max(1, int(result.retry_after_s))
        else:
            idx = min(attempts - 1, len(RETRY_BACKOFF_SEC) - 1)
            delay_s = RETRY_BACKOFF_SEC[idx]
        await self._repo.update_status(
            row.id,
            status="PENDING",
            attempts=attempts,
            next_attempt_at=now + delay_s * 1000,
            error=error,
        )
        return True

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.process_once()
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=0.25)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Telegram outbox worker error", extra={"job": "telegram"}
                )
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass


async def enqueue_telegram_test(
    session: AsyncSession,
    settings: Settings,
    *,
    clock: Callable[[], int] | None = None,
) -> Notification:
    now = (clock or now_ms)()
    dedupe_key = f"TEST:{now}:{uuid.uuid4().hex[:8]}"
    row = Notification(
        dedupe_key=dedupe_key,
        kind="TEST",
        signal_id=None,
        chat_id=settings.telegram_chat_id,
        text=format_test_message(),
        status="PENDING",
        attempts=0,
        next_attempt_at=None,
        expires_at=now + 600_000,
        created_at=now,
    )
    session.add(row)
    await session.commit()
    return row
