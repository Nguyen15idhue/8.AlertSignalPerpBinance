"""My Account (P3-D, tùy chọn, tắt mặc định): read-only Binance Futures.

- Guard allowlist: CHỈ GET 4 endpoint tài khoản; chặn mọi POST/PUT/DELETE và
  endpoint ngoài allowlist trước khi gọi HTTP.
- Key/secret chỉ đọc từ .env; không log key/signature; không trả về browser.
- Mọi request qua cùng RateLimiter, dùng bucket reserve.
- Dữ liệu account chỉ để hiển thị đối chiếu; KHÔNG dùng cho signal/paper/outcome.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.binance.ratelimit import Priority, RateLimiter
from app.binance.rest import (
    ApiStateSnapshot,
    ApiStateUnavailable,
    ApiStateStore,
    compute_block_state,
    parse_retry_after,
)
from app.config import Settings
from app.models import MyTrade

logger = logging.getLogger(__name__)

ALLOWED_ACCOUNT_PATHS: frozenset[str] = frozenset(
    {
        "/fapi/v3/balance",
        "/fapi/v3/positionRisk",
        "/fapi/v1/openOrders",
        "/fapi/v1/userTrades",
    }
)
ALLOWED_ACCOUNT_METHOD = "GET"
RECV_WINDOW_MS = 5_000
TRADE_LOOKBACK_LIMIT = 50


class AccountGuardError(ValueError):
    """Yêu cầu bị guard chặn (method/endpoint ngoài allowlist)."""


class AccountDisabledError(RuntimeError):
    """Module My Account tắt hoặc thiếu key read-only."""


class AccountApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def now_ms() -> int:
    return int(time.time() * 1000)


def validate_account_request(method: str, path: str) -> str:
    """Guard thuần: chỉ cho GET + đúng allowlist; ném AccountGuardError nếu sai."""
    method_up = str(method or "").strip().upper()
    if method_up != ALLOWED_ACCOUNT_METHOD:
        raise AccountGuardError(
            f"Chặn method {method_up or '?'} — My Account chỉ cho phép GET read-only"
        )
    if (
        not isinstance(path, str)
        or not path
        or "?" in path
        or ".." in path
        or not path.startswith("/")
        or path not in ALLOWED_ACCOUNT_PATHS
    ):
        raise AccountGuardError(f"Endpoint không nằm trong allowlist tài khoản: {path!r}")
    return path


class ReadOnlyAccountClient:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        limiter: RateLimiter,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        state_store: ApiStateStore | None = None,
        clock: Callable[[], int] | None = None,
        base_url: str | None = None,
        timeout: float = 10.0,
        worker: str = "account",
    ) -> None:
        self._settings_provider = settings_provider
        self._limiter = limiter
        self._state_store = state_store
        self._worker = worker
        self._clock = clock or now_ms
        self._timeout = timeout
        settings = settings_provider()
        self._base_url = (base_url or settings.binance_fapi_base_url).rstrip("/")
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            kwargs: dict[str, Any] = {
                "base_url": self._base_url,
                "timeout": httpx.Timeout(timeout, connect=min(5.0, timeout)),
                "follow_redirects": False,
                "headers": {"User-Agent": "pump-short-radar/1.0"},
            }
            if transport is not None:
                kwargs["transport"] = transport
            self._client = httpx.AsyncClient(**kwargs)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _credentials(self) -> tuple[str, str]:
        settings = self._settings_provider()
        if not settings.enable_private_account:
            raise AccountDisabledError("ENABLE_PRIVATE_ACCOUNT=false")
        key = settings.binance_api_key.strip()
        secret = settings.binance_api_secret.strip()
        if not key or not secret:
            raise AccountDisabledError("Thiếu BINANCE_API_KEY/BINANCE_API_SECRET")
        return key, secret

    async def _preflight(self) -> ApiStateSnapshot:
        """Đọc api_state dùng chung: đang bị ban → dừng; DB lỗi → fail-closed."""
        now = self._clock()
        if self._state_store is None:
            return ApiStateSnapshot()
        try:
            state = await self._state_store.get()
        except Exception as exc:
            raise AccountApiError(
                f"Không đọc được api_state (fail-closed): {type(exc).__name__}"
            ) from exc
        if state.is_blocked(now):
            try:
                self._limiter.set_ramp_until(state.ramp_until_ms)
            except Exception:
                pass
            raise AccountApiError(
                f"Binance REST đang bị chặn ({state.blocked_reason or '429'}) "
                f"tới {state.blocked_until_ms}",
                status_code=429,
            )
        try:
            self._limiter.set_ramp_until(
                state.ramp_until_ms if state.is_ramp(now) else 0
            )
        except Exception:
            pass
        return state

    async def _record_block(
        self, state: ApiStateSnapshot, status: int, response: httpx.Response
    ) -> None:
        settings = self._settings_provider()
        now = self._clock()
        retry_after_s = parse_retry_after(response.headers.get("retry-after"), now)
        candidate, wait_s = compute_block_state(
            settings,
            now,
            state,
            status,
            retry_after_s,
            worker=self._worker,
            jitter_s=0.0,
        )
        if self._state_store is not None:
            try:
                await self._state_store.save_block(candidate)
            except ApiStateUnavailable:
                logger.error(
                    "Không ghi được api_state sau %s (account); fail-closed trong RAM",
                    status,
                    extra={
                        "job": "rate_limit",
                        "context": {"status": status, "worker": self._worker},
                    },
                )
        try:
            self._limiter.set_ramp_until(candidate.ramp_until_ms)
        except Exception:
            pass
        logger.warning(
            "Binance REST rate limited (account)",
            extra={
                "job": "rate_limit",
                "context": {
                    "status": status,
                    "retry_after_s": retry_after_s,
                    "wait_s": wait_s,
                    "blocked_until_ms": candidate.blocked_until_ms,
                    "worker": self._worker,
                },
            },
        )

    async def request_readonly(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        weight: int = 5,
    ) -> Any:
        # Guard chạy trước mọi thứ: không gửi request, không đọc key nếu bị chặn.
        validate_account_request(method, path)
        key, secret = self._credentials()
        state = await self._preflight()
        query_params: dict[str, Any] = dict(params or {})
        query_params["timestamp"] = self._clock()
        query_params["recvWindow"] = RECV_WINDOW_MS
        query = urlencode(query_params)
        signature = hmac.new(
            secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        request_params = dict(query_params)
        request_params["signature"] = signature
        lease = await self._limiter.acquire(
            max(1, int(weight)),
            priority=Priority.COLD,
            bucket="reserve",
            timeout=self._timeout,
        )
        try:
            try:
                response = await self._client.request(
                    "GET",
                    path,
                    params=request_params,
                    headers={"X-MBX-APIKEY": key},
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise AccountApiError(
                    f"Lỗi mạng khi gọi {path}: {type(exc).__name__}"
                ) from exc
        finally:
            lease.release()
        raw_used = response.headers.get("X-MBX-USED-WEIGHT-1M") or response.headers.get(
            "x-mbx-used-weight-1m"
        )
        if raw_used and raw_used.isdigit():
            try:
                self._limiter.update_server_weight(int(raw_used), self._clock())
            except Exception:
                pass
        # Re-check state sau request: request khác có thể vừa bị ban.
        if response.status_code in (429, 418):
            await self._record_block(state, response.status_code, response)
            raise AccountApiError(
                f"Binance rate-limit HTTP {response.status_code} tại {path}",
                status_code=response.status_code,
            )
        if response.status_code >= 400:
            raise AccountApiError(
                f"Binance HTTP {response.status_code} tại {path}",
                status_code=response.status_code,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise AccountApiError(f"JSON không hợp lệ tại {path}") from exc

    async def get_balance(self) -> list[dict[str, Any]]:
        data = await self.request_readonly("GET", "/fapi/v3/balance", weight=5)
        return data if isinstance(data, list) else []

    async def get_positions(self) -> list[dict[str, Any]]:
        data = await self.request_readonly("GET", "/fapi/v3/positionRisk", weight=5)
        return data if isinstance(data, list) else []

    async def get_open_orders(self) -> list[dict[str, Any]]:
        data = await self.request_readonly("GET", "/fapi/v1/openOrders", weight=5)
        return data if isinstance(data, list) else []

    async def get_user_trades(
        self, symbol: str, *, limit: int = TRADE_LOOKBACK_LIMIT
    ) -> list[dict[str, Any]]:
        data = await self.request_readonly(
            "GET",
            "/fapi/v1/userTrades",
            params={"symbol": symbol.upper(), "limit": max(1, min(1000, limit))},
            weight=5,
        )
        return data if isinstance(data, list) else []


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def normalize_balances(raw: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw:
        asset = item.get("asset")
        if not isinstance(asset, str):
            continue
        balance = _to_float(item.get("balance")) or 0.0
        available = _to_float(item.get("availableBalance")) or 0.0
        cross = _to_float(item.get("crossWalletBalance")) or 0.0
        if balance == 0.0 and available == 0.0:
            continue
        out.append(
            {
                "asset": asset,
                "balance": balance,
                "available_balance": available,
                "cross_wallet_balance": cross,
            }
        )
    out.sort(key=lambda x: abs(x["balance"]), reverse=True)
    return out


def normalize_positions(raw: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw:
        amt = _to_float(item.get("positionAmt")) or 0.0
        if abs(amt) < 1e-12:
            continue
        symbol = item.get("symbol")
        if not isinstance(symbol, str):
            continue
        out.append(
            {
                "symbol": symbol,
                "position_side": str(item.get("positionSide") or "BOTH"),
                "position_amt": amt,
                "entry_price": _to_float(item.get("entryPrice")),
                "mark_price": _to_float(item.get("markPrice")),
                "unrealized_pnl": _to_float(item.get("unRealizedProfit")),
                "liquidation_price": _to_float(item.get("liquidationPrice")),
                "leverage": str(item.get("leverage") or ""),
            }
        )
    out.sort(key=lambda x: x["symbol"])
    return out


def normalize_open_orders(raw: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw:
        order_id = item.get("orderId")
        symbol = item.get("symbol")
        if order_id is None or not isinstance(symbol, str):
            continue
        out.append(
            {
                "order_id": int(order_id),
                "symbol": symbol,
                "side": str(item.get("side") or ""),
                "type": str(item.get("type") or ""),
                "price": _to_float(item.get("price")),
                "orig_qty": _to_float(item.get("origQty")),
                "executed_qty": _to_float(item.get("executedQty")),
                "status": str(item.get("status") or ""),
                "time": item.get("time"),
            }
        )
    out.sort(key=lambda x: (x["symbol"], x["order_id"]))
    return out


def normalize_trade(item: Mapping[str, Any]) -> dict[str, Any] | None:
    trade_id = item.get("id")
    symbol = item.get("symbol")
    if trade_id is None or not isinstance(symbol, str):
        return None
    return {
        "trade_id": int(trade_id),
        "symbol": symbol,
        "side": str(item.get("side") or ""),
        "price": _to_float(item.get("price")),
        "qty": _to_float(item.get("qty")),
        "quote_qty": _to_float(item.get("quoteQty")),
        "realized_pnl": _to_float(item.get("realizedPnl")),
        "commission": _to_float(item.get("commission")),
        "time": int(item["time"]) if item.get("time") is not None else None,
        "order_id": int(item["orderId"]) if item.get("orderId") is not None else None,
        "raw": dict(item),
    }


@dataclass(slots=True)
class AccountTradesPage:
    items: list[dict[str, Any]]
    total: int
    page: int
    page_size: int


class AccountRepository(Protocol):
    async def upsert_trades(self, trades: Sequence[Mapping[str, Any]]) -> int: ...

    async def list_trades(
        self,
        *,
        symbol: str | None = None,
        from_ms: int | None = None,
        to_ms: int | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> AccountTradesPage: ...


class SqlAccountRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert_trades(self, trades: Sequence[Mapping[str, Any]]) -> int:
        count = 0
        async with self._session_factory() as session:
            for row in trades:
                trade_id = row.get("trade_id")
                if trade_id is None:
                    continue
                existing = await session.get(MyTrade, int(trade_id))
                if existing is None:
                    session.add(
                        MyTrade(
                            trade_id=int(trade_id),
                            symbol=str(row.get("symbol") or ""),
                            side=row.get("side"),
                            price=row.get("price"),
                            qty=row.get("qty"),
                            quote_qty=row.get("quote_qty"),
                            realized_pnl=row.get("realized_pnl"),
                            commission=row.get("commission"),
                            time=row.get("time"),
                            order_id=row.get("order_id"),
                            raw=row.get("raw"),
                        )
                    )
                else:
                    existing.symbol = str(row.get("symbol") or existing.symbol)
                    existing.side = row.get("side")
                    existing.price = row.get("price")
                    existing.qty = row.get("qty")
                    existing.quote_qty = row.get("quote_qty")
                    existing.realized_pnl = row.get("realized_pnl")
                    existing.commission = row.get("commission")
                    existing.time = row.get("time")
                    existing.order_id = row.get("order_id")
                    existing.raw = row.get("raw")
                count += 1
            await session.commit()
        return count

    async def list_trades(
        self,
        *,
        symbol: str | None = None,
        from_ms: int | None = None,
        to_ms: int | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> AccountTradesPage:
        conds = []
        if symbol:
            conds.append(MyTrade.symbol == symbol.upper())
        if from_ms is not None:
            conds.append(MyTrade.time >= from_ms)
        if to_ms is not None:
            conds.append(MyTrade.time <= to_ms)
        async with self._session_factory() as session:
            total = int(
                (
                    await session.scalar(
                        select(func.count()).select_from(MyTrade).where(*conds)
                    )
                )
                or 0
            )
            rows = (
                await session.execute(
                    select(MyTrade)
                    .where(*conds)
                    .order_by(MyTrade.time.desc(), MyTrade.trade_id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars().all()
        items = [
            {
                "trade_id": int(r.trade_id),
                "symbol": r.symbol,
                "side": r.side,
                "price": r.price,
                "qty": r.qty,
                "quote_qty": r.quote_qty,
                "realized_pnl": r.realized_pnl,
                "commission": r.commission,
                "time": r.time,
                "order_id": r.order_id,
            }
            for r in rows
        ]
        return AccountTradesPage(
            items=items, total=total, page=page, page_size=page_size
        )


class AccountService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        client: Any,
        repository: AccountRepository,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._client = client
        self._repo = repository
        self._clock = clock or now_ms
        self.last_summary: dict[str, Any] | None = None
        self.last_sync_at_ms: int | None = None
        self.last_error: str | None = None

    def _enabled(self, settings: Settings) -> bool:
        return bool(
            settings.enable_private_account
            and settings.binance_api_key.strip()
            and settings.binance_api_secret.strip()
        )

    async def sync_once(self) -> dict[str, Any]:
        settings = self._settings_provider()
        if not self._enabled(settings):
            raise AccountDisabledError(
                "My Account tắt hoặc thiếu key read-only"
            )
        balances_raw = await self._client.get_balance()
        positions_raw = await self._client.get_positions()
        orders_raw = await self._client.get_open_orders()
        positions = normalize_positions(positions_raw)
        orders = normalize_open_orders(orders_raw)
        symbols = {p["symbol"] for p in positions} | {o["symbol"] for o in orders}
        fills: list[dict[str, Any]] = []
        for symbol in sorted(symbols):
            raw_trades = await self._client.get_user_trades(symbol)
            for item in raw_trades:
                norm = normalize_trade(item)
                if norm is not None:
                    fills.append(norm)
        saved = await self._repo.upsert_trades(fills) if fills else 0
        now = self._clock()
        summary = {
            "enabled": True,
            "synced_at": now,
            "balances": normalize_balances(balances_raw),
            "positions": positions,
            "open_orders": orders,
            "counts": {
                "balances": len(normalize_balances(balances_raw)),
                "positions": len(positions),
                "open_orders": len(orders),
                "trades_saved": saved,
            },
            "last_error": None,
        }
        self.last_summary = summary
        self.last_sync_at_ms = now
        self.last_error = None
        return summary

    async def get_summary(self, *, refresh_if_stale: bool = True) -> dict[str, Any]:
        settings = self._settings_provider()
        if not self._enabled(settings):
            raise AccountDisabledError(
                "My Account tắt hoặc thiếu key read-only"
            )
        now = self._clock()
        stale = (
            self.last_summary is None
            or self.last_sync_at_ms is None
            or now - self.last_sync_at_ms >= settings.private_api_poll_sec * 1000
        )
        if refresh_if_stale and stale:
            try:
                return await self.sync_once()
            except Exception as exc:
                self.last_error = type(exc).__name__
                if self.last_summary is not None:
                    cached = dict(self.last_summary)
                    cached["last_error"] = self.last_error
                    return cached
                raise
        assert self.last_summary is not None
        return self.last_summary

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            settings = self._settings_provider()
            interval = (
                float(settings.private_api_poll_sec)
                if self._enabled(settings)
                else 15.0
            )
            if self._enabled(settings):
                try:
                    await self.sync_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = type(exc).__name__
                    logger.warning(
                        "Account sync error",
                        extra={
                            "job": "account_sync",
                            "context": {"error": type(exc).__name__},
                        },
                    )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
