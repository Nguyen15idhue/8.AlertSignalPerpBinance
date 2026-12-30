from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import ROOT_DIR, Settings
from app.binance.rest import ApiStateSnapshot
from app.main import create_app
from app.services.account import (
    ALLOWED_ACCOUNT_PATHS as GUARD_ALLOWED_PATHS,
    AccountApiError,
    AccountDisabledError,
    AccountGuardError,
    AccountService,
    ReadOnlyAccountClient,
    normalize_balances,
    normalize_open_orders,
    normalize_positions,
    normalize_trade,
    validate_account_request,
)

ENV_EXAMPLE = ROOT_DIR / ".env.example"
API_KEY = "FAKE_READONLY_KEY_123"
API_SECRET = "FAKE_READONLY_SECRET_456"


def make_settings(**overrides):
    base = {
        "enable_private_account": True,
        "binance_api_key": API_KEY,
        "binance_api_secret": API_SECRET,
        "telegram_chat_id": "chat-test",
    }
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


class FakeLease:
    def __init__(self, log: list[dict[str, Any]], weight: int, priority: Any, bucket: str):
        self._log = log
        self.weight = weight
        self.priority = priority
        self.bucket = bucket
        self.released = False

    def release(self) -> None:
        self.released = True
        self._log[-1]["released"] = True


class FakeLimiter:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []
        self.ramp_until = 0
        self.server_weight = 0

    async def acquire(self, weight, *, priority=None, bucket="prod", timeout=None):
        self.calls.append(
            {
                "weight": weight,
                "priority": priority,
                "bucket": bucket,
                "timeout": timeout,
                "released": False,
            }
        )
        return FakeLease(self.calls, weight, priority, bucket)

    def set_ramp_until(self, value):
        self.ramp_until = value

    def update_server_weight(self, value, now):
        self.server_weight = value


class FakeStateStore:
    def __init__(self, state: ApiStateSnapshot | None = None):
        self.state = state or ApiStateSnapshot()
        self.saved: list[ApiStateSnapshot] = []

    async def get(self):
        return self.state

    async def save_block(self, candidate):
        self.saved.append(candidate)
        self.state = candidate
        return candidate


ALLOWED_EXPECTED = {
    "/fapi/v3/balance",
    "/fapi/v3/positionRisk",
    "/fapi/v1/openOrders",
    "/fapi/v1/userTrades",
}


def test_guard_allowlist_exact_paths_and_blocks_write_methods():
    assert GUARD_ALLOWED_PATHS == ALLOWED_EXPECTED
    for path in ALLOWED_EXPECTED:
        assert validate_account_request("GET", path) == path
        assert validate_account_request("get", path) == path
    for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
        with pytest.raises(AccountGuardError):
            validate_account_request(method, "/fapi/v3/balance")
    bad_paths = [
        "/fapi/v1/order",
        "/fapi/v1/order/test",
        "/fapi/v1/allOpenOrders",
        "/fapi/v1/batchOrders",
        "/fapi/v1/leverage",
        "/fapi/v1/marginType",
        "/fapi/v1/positionSide/dual",
        "/fapi/v2/account",
        "/fapi/v3/balance?x=1",
        "/fapi/v3/balance/../order",
        "fapi/v3/balance",
        "",
        None,
    ]
    for path in bad_paths:
        with pytest.raises(AccountGuardError):
            validate_account_request("GET", path)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_guard_blocks_before_any_http_and_disabled_makes_no_request():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=[])

    limiter = FakeLimiter()
    client = ReadOnlyAccountClient(
        lambda: make_settings(),
        limiter,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
    )
    # POST/DELETE/endpoint ngoài allowlist bị chặn trước HTTP + không lấy limiter
    for method, path in (
        ("POST", "/fapi/v1/order"),
        ("DELETE", "/fapi/v1/allOpenOrders"),
        ("GET", "/fapi/v1/order"),
        ("PUT", "/fapi/v3/balance"),
    ):
        with pytest.raises(AccountGuardError):
            await client.request_readonly(method, path)
    assert calls == []
    assert limiter.calls == []

    # Tắt module → không gửi request, không lấy limiter
    disabled = ReadOnlyAccountClient(
        lambda: make_settings(enable_private_account=False),
        limiter,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AccountDisabledError):
        await disabled.get_balance()
    # Thiếu key cũng không gửi request
    missing_key = ReadOnlyAccountClient(
        lambda: make_settings(binance_api_key="", binance_api_secret=""),
        limiter,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AccountDisabledError):
        await missing_key.get_open_orders()
    assert calls == []
    assert limiter.calls == []
    await client.aclose()
    await disabled.aclose()
    await missing_key.aclose()


@pytest.mark.asyncio
async def test_enabled_client_signs_get_uses_reserve_bucket_and_hides_secret():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"asset": "USDT", "balance": "10.5"}])

    limiter = FakeLimiter()
    now = 1_700_000_000_000
    client = ReadOnlyAccountClient(
        lambda: make_settings(),
        limiter,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
        clock=lambda: now,
    )
    data = await client.get_balance()
    assert data == [{"asset": "USDT", "balance": "10.5"}]
    assert len(seen) == 1
    req = seen[0]
    assert req.method == "GET"
    assert req.url.path == "/fapi/v3/balance"
    assert req.headers.get("X-MBX-APIKEY") == API_KEY
    raw_query = req.url.query.decode()
    parts = raw_query.split("&")
    sig_parts = [p for p in parts if p.startswith("signature=")]
    assert len(sig_parts) == 1
    sig = sig_parts[0].split("=", 1)[1]
    payload_query = "&".join(p for p in parts if not p.startswith("signature="))
    expected = hmac.new(
        API_SECRET.encode(), payload_query.encode(), hashlib.sha256
    ).hexdigest()
    assert sig == expected
    assert f"timestamp={now}" in payload_query
    assert "recvWindow=5000" in payload_query
    # Qua cùng limiter, bucket reserve, lease đã release
    assert len(limiter.calls) == 1
    assert limiter.calls[0]["bucket"] == "reserve"
    assert limiter.calls[0]["weight"] == 5
    assert limiter.calls[0]["released"] is True

    # 429/418/4xx: raise lỗi an toàn, không lộ key/signature/secret
    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"code": -1003, "msg": "Too many requests"})

    limiter2 = FakeLimiter()
    err_client = ReadOnlyAccountClient(
        lambda: make_settings(),
        limiter2,  # type: ignore[arg-type]
        transport=httpx.MockTransport(err_handler),
        clock=lambda: now,
    )
    with pytest.raises(AccountApiError) as exc_info:
        await err_client.get_positions()
    msg = str(exc_info.value)
    assert exc_info.value.status_code == 429
    assert API_KEY not in msg and API_SECRET not in msg and "signature" not in msg.lower()
    assert limiter2.calls[0]["released"] is True
    await client.aclose()
    await err_client.aclose()


@pytest.mark.asyncio
async def test_account_respects_global_api_state_block_and_records_429():
    now = 1_700_000_000_000
    blocked_store = FakeStateStore(
        ApiStateSnapshot(blocked_until_ms=now + 60_000, blocked_reason="418")
    )
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=[])

    limiter = FakeLimiter()
    blocked_client = ReadOnlyAccountClient(
        lambda: make_settings(),
        limiter,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
        state_store=blocked_store,  # type: ignore[arg-type]
        clock=lambda: now,
    )
    with pytest.raises(AccountApiError):
        await blocked_client.get_balance()
    # Đang bị ban toàn cục → không gửi HTTP, không lấy limiter
    assert calls == []
    assert limiter.calls == []
    await blocked_client.aclose()

    # 429: ghi block vào api_state dùng chung + trả lỗi an toàn
    ok_store = FakeStateStore()
    limiter2 = FakeLimiter()

    def handler_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"}, json={"msg": "ban"})

    c2 = ReadOnlyAccountClient(
        lambda: make_settings(),
        limiter2,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler_429),
        state_store=ok_store,  # type: ignore[arg-type]
        clock=lambda: now,
    )
    with pytest.raises(AccountApiError) as exc_info:
        await c2.get_open_orders()
    assert exc_info.value.status_code == 429
    assert len(ok_store.saved) == 1
    saved = ok_store.saved[0]
    assert saved.blocked_reason == "429"
    assert saved.blocked_until_ms >= now + 30_000
    assert saved.last_worker == "account"
    assert limiter2.ramp_until == saved.ramp_until_ms
    assert API_KEY not in str(exc_info.value)
    await c2.aclose()


def test_normalizers_filter_and_map_fields():
    balances = normalize_balances(
        [
            {"asset": "USDT", "balance": "100.5", "availableBalance": "80", "crossWalletBalance": "90"},
            {"asset": "BNB", "balance": "0", "availableBalance": "0"},
            {"bad": 1},
        ]
    )
    assert balances == [
        {
            "asset": "USDT",
            "balance": 100.5,
            "available_balance": 80.0,
            "cross_wallet_balance": 90.0,
        }
    ]
    positions = normalize_positions(
        [
            {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.010", "entryPrice": "100", "markPrice": "101", "unRealizedProfit": "1.0", "liquidationPrice": "0", "leverage": "5"},
            {"symbol": "ETHUSDT", "positionAmt": "0"},
        ]
    )
    assert len(positions) == 1
    assert positions[0]["symbol"] == "BTCUSDT"
    assert positions[0]["position_amt"] == pytest.approx(0.01)
    assert positions[0]["unrealized_pnl"] == pytest.approx(1.0)
    orders = normalize_open_orders(
        [
            {"orderId": 9, "symbol": "BTCUSDT", "side": "SELL", "type": "LIMIT", "price": "110", "origQty": "0.01", "executedQty": "0", "status": "NEW", "time": 123},
            {"symbol": "X"},
        ]
    )
    assert len(orders) == 1 and orders[0]["order_id"] == 9
    tr = normalize_trade(
        {"id": 77, "symbol": "BTCUSDT", "side": "SELL", "price": "110", "qty": "0.01", "quoteQty": "1.1", "realizedPnl": "0.2", "commission": "0.001", "time": 456, "orderId": 9}
    )
    assert tr is not None
    assert tr["trade_id"] == 77 and tr["order_id"] == 9
    assert tr["realized_pnl"] == pytest.approx(0.2)
    assert normalize_trade({"symbol": "BTCUSDT"}) is None


class FakeAccountClient:
    def __init__(self):
        self.calls: list[str] = []

    async def get_balance(self):
        self.calls.append("balance")
        return [{"asset": "USDT", "balance": "100", "availableBalance": "90"}]

    async def get_positions(self):
        self.calls.append("positions")
        return [
            {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.01", "entryPrice": "100", "markPrice": "101", "unRealizedProfit": "1"}
        ]

    async def get_open_orders(self):
        self.calls.append("orders")
        return [
            {"orderId": 9, "symbol": "ETHUSDT", "side": "SELL", "type": "LIMIT", "price": "200", "origQty": "1", "executedQty": "0", "status": "NEW", "time": 1}
        ]

    async def get_user_trades(self, symbol, *, limit=50):
        self.calls.append(f"trades:{symbol}")
        return [
            {"id": 500 + (1 if symbol == "BTCUSDT" else 2), "symbol": symbol, "side": "SELL", "price": "100", "qty": "0.01", "quoteQty": "1", "realizedPnl": "0", "commission": "0.001", "time": 1000, "orderId": 9}
        ]


class FakeAccountRepo:
    def __init__(self):
        self.rows: dict[int, dict[str, Any]] = {}

    async def upsert_trades(self, trades):
        for t in trades:
            self.rows[t["trade_id"]] = dict(t)
        return len(trades)

    async def list_trades(self, *, symbol=None, from_ms=None, to_ms=None, page=1, page_size=50):
        from app.services.account import AccountTradesPage

        items = list(self.rows.values())
        return AccountTradesPage(items=items, total=len(items), page=page, page_size=page_size)


@pytest.mark.asyncio
async def test_account_service_disabled_no_calls_and_enabled_saves_trades():
    client = FakeAccountClient()
    repo = FakeAccountRepo()
    disabled_settings = make_settings(enable_private_account=False)
    service = AccountService(lambda: disabled_settings, client, repo, clock=lambda: 1234)
    with pytest.raises(AccountDisabledError):
        await service.sync_once()
    assert client.calls == []
    assert repo.rows == {}

    settings = make_settings()
    service2 = AccountService(lambda: settings, client, repo, clock=lambda: 1234)
    summary = await service2.sync_once()
    assert summary["synced_at"] == 1234
    assert summary["counts"]["positions"] == 1
    assert summary["counts"]["open_orders"] == 1
    assert summary["counts"]["trades_saved"] == 2
    assert "balance" in client.calls and "orders" in client.calls
    assert "trades:BTCUSDT" in client.calls and "trades:ETHUSDT" in client.calls
    assert set(repo.rows.keys()) == {501, 502}
    # Không trả key/secret trong summary
    assert API_KEY not in str(summary) and API_SECRET not in str(summary)
    # get_summary dùng cache nếu chưa stale (< poll sec)
    calls_before = len(client.calls)
    again = await service2.get_summary()
    assert again["synced_at"] == 1234
    assert len(client.calls) == calls_before


def _auth():
    token = base64.b64encode(b"admin:change_me_web_password").decode()
    return {"Authorization": f"Basic {token}"}


class FakeDB:
    async def ping(self):
        return True

    async def count_pending_notifications(self):
        return 0

    async def close(self):
        pass


class FakeConn:
    async def check_all(self):
        return {}

    def health_summary(self):
        return {"status": "ok"}


class FakeAccountService:
    async def get_summary(self):
        return {
            "enabled": True,
            "synced_at": 1000,
            "balances": [],
            "positions": [],
            "open_orders": [],
            "counts": {"balances": 0, "positions": 0, "open_orders": 0, "trades_saved": 0},
            "last_error": None,
        }


def test_account_routes_hidden_when_disabled_and_visible_when_enabled():
    disabled_app = create_app(
        settings=make_settings(enable_private_account=False),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    with TestClient(disabled_app) as client:
        assert client.get("/account", headers=_auth()).status_code == 404
        assert client.get("/api/account/summary", headers=_auth()).status_code == 404
        assert client.get("/api/account/trades", headers=_auth()).status_code == 404
        home = client.get("/", headers=_auth())
        assert home.status_code == 200
        assert 'href="/account"' not in home.text

    enabled_app = create_app(
        settings=make_settings(),
        database=FakeDB(),
        connectivity=FakeConn(),
        start_background=False,
    )
    with TestClient(enabled_app) as client:
        page = client.get("/account", headers=_auth())
        assert page.status_code == 200
        assert 'href="/account"' in page.text
        assert API_KEY not in page.text and API_SECRET not in page.text
        # Chưa có account_service → 503, không tự gọi Binance
        assert client.get("/api/account/summary", headers=_auth()).status_code == 503
        assert client.get("/api/account/trades", headers=_auth()).status_code == 200
        enabled_app.state.account_service = FakeAccountService()
        res = client.get("/api/account/summary", headers=_auth())
        assert res.status_code == 200
        assert res.json()["counts"]["positions"] == 0
