from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest

from app.config import ROOT_DIR, Settings
from app.services.telegram import (
    NotificationView,
    TelegramClient,
    TelegramOutbox,
    TelegramSendResult,
    format_pump_message,
    format_test_message,
)
from app.services.signals import SignalCreate

ENV_EXAMPLE = ROOT_DIR / ".env.example"
FAKE_TOKEN = "123456:FAKE_TELEGRAM_SECRET"


def make_settings(**overrides):
    base = {
        "telegram_bot_token": FAKE_TOKEN,
        "telegram_chat_id": "-100123",
        "telegram_api_base_url": "https://tg.test",
        "public_base_url": "http://radar.local:8080",
    }
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


def sample_signal(**overrides) -> SignalCreate:
    base = dict(
        symbol="COLLECTUSDT",
        trigger_time=1_700_000_060_000,
        detected_at=1_700_000_061_000,
        trigger_price=0.03612,
        leg_start_at=1_700_000_000_000,
        leg_duration_min=34,
        base_low=0.032,
        leg_gain_pct=9.7,
        chg_1m_pct=1.2,
        chg_5m_pct=5.2,
        chg_15m_pct=11.4,
        chg_1h_pct=18.9,
        qv_5m=412_300.0,
        vol_ratio_5m=18.3,
        taker_buy_1m=0.7,
        taker_buy_5m=0.72,
        score=71.0,
        market_cap_usd=45_200_000.0,
        qv24_usd=17_700_000.0,
        funding_rate=0.00011,
        basis_pct=0.32,
        flags={"funding_neg": False, "extended": False, "mcap_unknown": False},
        alert_status="QUEUED",
    )
    base.update(overrides)
    return SignalCreate(**base)


def test_format_pump_message_structure_html_escape_and_length():
    text = format_pump_message(sample_signal(symbol="<X>&USDT"), public_base_url="http://radar.local:8080")
    assert "&lt;X&gt;&amp;USDT" in text
    assert "<X>" not in text
    assert "PUMP SIGNAL" in text
    assert "0.03612" in text
    assert "5m +5.20%" in text
    assert "KL 5m: $412.3k" in text
    assert "18.3× nền 60'" in text
    assert "Taker-buy 5m: 72%" in text
    assert "Score 71/100" in text
    assert "MCap $45.20M" in text
    assert "QV24 $17.70M" in text
    assert "Funding +0.011%" in text
    assert "Basis +0.32%" in text
    assert "Leg: 34'/120'" in text
    assert "http://radar.local:8080/?symbol=" in text
    assert "https://www.binance.com/vi/futures/" in text
    assert len(text) <= 4096
    assert text.startswith("🚨")
    assert format_test_message("") != ""
    with pytest.raises(ValueError):
        format_pump_message({"symbol": ""})


def test_format_pump_flags_and_truncate():
    text = format_pump_message(
        sample_signal(
            flags={"funding_neg": True, "extended": True, "mcap_unknown": True},
            market_cap_usd=None,
            funding_rate=-0.003,
            basis_pct=-3.5,
        )
    )
    assert "Funding âm/perp discount" in text
    assert "extended" in text
    assert "Chưa có market cap" in text
    long = format_pump_message(
        sample_signal(symbol="A" * 24),
        public_base_url="http://r/" + "x" * 5000,
    )
    assert len(long) <= 4096


@pytest.mark.asyncio
async def test_telegram_client_success_429_and_no_token_leak():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode()
        calls.append({"url": str(request.url), "body": body})
        assert "parse_mode" in body and "HTML" in body
        if "ok" in body:
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        if "429" in body:
            return httpx.Response(
                429,
                json={"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 30}},
            )
        return httpx.Response(400, json={"ok": False, "description": "Bad Request"})

    settings = make_settings()
    client = TelegramClient(lambda: settings, transport=httpx.MockTransport(handler))
    ok = await client.send_message("-100", "ok")
    assert ok.ok is True
    limited = await client.send_message("-100", "429")
    assert limited.ok is False and limited.retry_after_s == 30
    bad = await client.send_message("-100", "bad")
    assert bad.ok is False and bad.status_code == 400
    assert FAKE_TOKEN not in (bad.error or "")
    # token xuất hiện trong URL request nhưng không được trả trong result
    assert all("sendMessage" in c["url"] for c in calls)
    empty = await client.send_message("-100", "   ")
    assert empty.ok is False and empty.error == "empty_message"


class FakeOutboxRepo:
    def __init__(self, rows: list[NotificationView] | None = None):
        self.rows = {r.id: r for r in (rows or [])}
        self.signal_status: dict[int, str] = {}

    async def expire_overdue(self, now: int) -> int:
        n = 0
        for r in self.rows.values():
            if r.status == "PENDING" and r.expires_at is not None and r.expires_at < now:
                r.status = "EXPIRED"
                if r.kind == "PUMP" and r.signal_id is not None:
                    self.signal_status[r.signal_id] = "SUPPRESSED_STALE"
                n += 1
        return n

    async def fetch_due(self, now: int, limit: int = 50) -> list[NotificationView]:
        due = [
            r
            for r in self.rows.values()
            if r.status == "PENDING"
            and (r.next_attempt_at is None or r.next_attempt_at <= now)
        ]
        due.sort(key=lambda r: (-r.score, r.created_at, r.id))
        return due[:limit]

    async def update_status(self, notification_id: int, **kw: Any) -> None:
        r = self.rows[notification_id]
        self.rows[notification_id] = replace(
            r,
            status=kw["status"],
            attempts=kw["attempts"],
            next_attempt_at=kw.get("next_attempt_at"),
            error=kw.get("error", r.error),
        )
        if kw.get("signal_id") is not None and kw.get("signal_status"):
            self.signal_status[kw["signal_id"]] = kw["signal_status"]


class FakeClient:
    def __init__(self, results: list[TelegramSendResult]):
        self.results = list(results)
        self.sent: list[tuple[str, str]] = []

    async def send_message(self, chat_id: str, text: str) -> TelegramSendResult:
        self.sent.append((chat_id, text))
        return self.results.pop(0) if self.results else TelegramSendResult(ok=True)


def _row(id: int, **kw) -> NotificationView:
    base = dict(
        id=id,
        dedupe_key=f"PUMP:{id}",
        kind="PUMP",
        signal_id=id,
        chat_id="-100",
        text="hello <b>world</b>",
        status="PENDING",
        attempts=0,
        next_attempt_at=None,
        expires_at=10_000_000,
        created_at=1000 + id,
        score=50.0,
    )
    base.update(kw)
    return NotificationView(**base)


@pytest.mark.asyncio
async def test_outbox_expired_not_sent_and_signal_status_stale():
    repo = FakeOutboxRepo([_row(1, expires_at=500)])
    client = FakeClient([])
    outbox = TelegramOutbox(lambda: make_settings(), repository=repo, client=client, clock=lambda: 1000)
    assert await outbox.process_once(now_ms_value=1000) is True
    assert repo.rows[1].status == "EXPIRED"
    assert repo.signal_status[1] == "SUPPRESSED_STALE"
    assert client.sent == []


@pytest.mark.asyncio
async def test_outbox_success_and_429_retry_after_and_failed_max_attempts():
    repo = FakeOutboxRepo([_row(1, score=90.0), _row(2, score=10.0)])
    client = FakeClient(
        [
            TelegramSendResult(ok=True, status_code=200),
            TelegramSendResult(ok=False, status_code=429, retry_after_s=30, error="429"),
            TelegramSendResult(ok=False, status_code=500, error="err"),
            TelegramSendResult(ok=False, status_code=500, error="err"),
        ]
    )
    settings = make_settings(tg_max_msg_per_sec=10)
    outbox = TelegramOutbox(lambda: settings, repository=repo, client=client, clock=lambda: 1000)
    # Ưu tiên score cao trong backlog
    assert await outbox.process_once(now_ms_value=1000) is True
    assert repo.rows[1].status == "SENT" and repo.signal_status[1] == "SENT"
    assert client.sent[0][1] == "hello <b>world</b>"
    # Gửi message 2: 429 lần 1 → PENDING với next_attempt = now + 30s
    assert await outbox.process_once(now_ms_value=2000) is True
    assert repo.rows[2].status == "PENDING"
    assert repo.rows[2].attempts == 1
    assert repo.rows[2].next_attempt_at == 2000 + 30_000
    # Chưa đến hạn → không gửi
    assert await outbox.process_once(now_ms_value=10_000) is False
    # Đến hạn: lỗi 500 lần 2, rồi lần 3 → FAILED + signal FAILED
    assert await outbox.process_once(now_ms_value=32_000) is True
    assert repo.rows[2].status == "PENDING" and repo.rows[2].attempts == 2
    assert await outbox.process_once(now_ms_value=32_000 + 5_000) is True
    # backoff lần 2 = 5s: next_attempt = 32k + 5k = 37k; gọi ở 37k
    assert repo.rows[2].attempts == 3
    assert repo.rows[2].status == "FAILED"
    assert repo.signal_status[2] == "FAILED"


@pytest.mark.asyncio
async def test_outbox_empty_text_failed_and_rate_limit_per_chat():
    repo = FakeOutboxRepo(
        [
            _row(1, text="   "),
            _row(2, text="ok"),
            _row(3, text="ok2", score=10),
        ]
    )
    client = FakeClient([TelegramSendResult(ok=True), TelegramSendResult(ok=True)])
    settings = make_settings(tg_max_msg_per_sec=1)  # 1000ms/chat
    outbox = TelegramOutbox(lambda: settings, repository=repo, client=client, clock=lambda: 1000)
    assert await outbox.process_once(now_ms_value=1000) is True
    assert repo.rows[1].status == "FAILED" and repo.rows[1].attempts == 1
    # gửi tin 2 ở 2000? rate chưa có last_sent cho chat; ok
    assert await outbox.process_once(now_ms_value=2000) is True
    assert repo.rows[2].status == "SENT"
    # tin 3 cùng chat trong <1s → bị chặn rate
    assert await outbox.process_once(now_ms_value=2500) is False
    assert repo.rows[3].status == "PENDING"
    assert await outbox.process_once(now_ms_value=3000) is True
    assert repo.rows[3].status == "SENT"
