"""WebSocket Binance USDⓈ-M mark price + funding metadata (P1-C1/C2).

- Route bắt buộc `/market` (mặc định BINANCE_WS_BASE_URL=wss://fstream.binance.com/market)
  cho `!markPrice@arr@1s`; root `/ws` chỉ push `/public` nên sẽ im lặng.
- Chỉ giữ RAM `live[symbol]`, không ghi DB từng giây.
- Parser chịu lỗi: message thiếu field/lỗi/symbol lạ chỉ bỏ qua, không chết task.
- Reconnect exponential 1→2→4→…→max + jitter; stale quá WS_STALE_SEC → reconnect;
  chủ động làm mới sau 23h.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from websockets.asyncio.client import connect as ws_connect

from app.binance.rest import BinanceRestClient
from app.config import Settings

logger = logging.getLogger(__name__)

MARK_PRICE_WS_PATH = "/ws/!markPrice@arr@1s"
MAX_WS_MESSAGE_BYTES = 8 * 1024 * 1024
WS_REFRESH_AFTER_MS = 23 * 60 * 60 * 1000
FUNDING_INFO_REFRESH_MS = 12 * 60 * 60 * 1000
DEFAULT_FUNDING_INTERVAL_HOURS = 8


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class MarkPrice:
    symbol: str
    mark: float
    index: float | None
    funding_rate: float | None
    next_funding_time_ms: int | None
    ts_ms: int

    @property
    def basis_pct(self) -> float | None:
        if self.index is None or self.index <= 0:
            return None
        return (self.mark / self.index - 1.0) * 100.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "mark": self.mark,
            "index": self.index,
            "funding": self.funding_rate,
            "next_funding": self.next_funding_time_ms,
            "ts": self.ts_ms,
            "basis_pct": self.basis_pct,
        }


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def parse_mark_price_message(
    raw: str | bytes | dict[str, Any] | list[Any], *, received_at_ms: int
) -> list[MarkPrice]:
    """Parse `!markPrice@arr@1s`; lỗi/thiếu field/symbol lạ bị bỏ qua."""
    try:
        payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (ValueError, TypeError, UnicodeDecodeError):
        return []
    items = payload if isinstance(payload, list) else [payload]
    result: list[MarkPrice] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        symbol = item.get("s")
        if not isinstance(symbol, str) or not symbol.strip():
            continue
        mark = _to_float(item.get("p"))
        if mark is None or mark <= 0:
            continue
        index = _to_float(item.get("i"))
        funding = _to_float(item.get("r"))
        next_funding = _to_int(item.get("T"))
        result.append(
            MarkPrice(
                symbol=symbol.strip().upper(),
                mark=mark,
                index=index if index is not None and index > 0 else None,
                funding_rate=funding,
                next_funding_time_ms=next_funding,
                ts_ms=received_at_ms,
            )
        )
    return result


class MarkPriceStore:
    def __init__(self) -> None:
        self._live: dict[str, MarkPrice] = {}
        self.last_msg_at_ms: int | None = None
        self.last_parse_error: str | None = None
        self.messages_total = 0
        self.symbols_seen_total = 0
        self.connected = False

    def apply(self, prices: list[MarkPrice]) -> int:
        for price in prices:
            self._live[price.symbol] = price
        if prices:
            self.last_msg_at_ms = max(p.ts_ms for p in prices)
            self.messages_total += 1
            self.symbols_seen_total += len(prices)
        return len(prices)

    def get(self, symbol: str) -> MarkPrice | None:
        return self._live.get(symbol.upper())

    def all(self) -> dict[str, MarkPrice]:
        return dict(self._live)

    def mark_prices(self) -> dict[str, float]:
        return {sym: price.mark for sym, price in self._live.items()}

    def snapshot(self) -> list[dict[str, Any]]:
        return [price.as_dict() for price in self._live.values()]

    def age_s(self, now: int | None = None) -> float | None:
        if self.last_msg_at_ms is None:
            return None
        current = now if now is not None else now_ms()
        return round(max(0.0, (current - self.last_msg_at_ms) / 1000.0), 1)

    def clear(self) -> None:
        self._live.clear()


class MarkPriceStream:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        store: MarkPriceStore | None = None,
        *,
        connect_func: Callable[..., Any] | None = None,
        clock: Callable[[], int] | None = None,
        rng: random.Random | None = None,
        on_update: Callable[[list[MarkPrice]], Any] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self.store = store or MarkPriceStore()
        self._connect = connect_func or ws_connect
        self._clock = clock or now_ms
        self._rng = rng or random.Random()
        self._on_update = on_update
        self.connected = False
        self.reconnect_count = 0
        self.last_error: str | None = None
        self.last_connect_at_ms: int | None = None

    def _ws_url(self) -> str:
        settings = self._settings_provider()
        return f"{settings.binance_ws_base_url.rstrip('/')}{MARK_PRICE_WS_PATH}"

    async def _handle_raw(self, raw: str | bytes) -> int:
        received = self._clock()
        prices = parse_mark_price_message(raw, received_at_ms=received)
        if not prices:
            self.store.last_parse_error = "empty_or_invalid_markprice_message"
            return 0
        count = self.store.apply(prices)
        if self._on_update is not None:
            try:
                result = self._on_update(prices)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception(
                    "Mark price on_update callback failed", extra={"job": "ws_markprice"}
                )
        return count

    async def run_once(self, stop_event: asyncio.Event) -> bool:
        """Một phiên kết nối; trả True nếu kết nối thành công ít nhất 1 lần."""
        settings_snapshot = self._settings_provider()
        url = self._ws_url()
        connected_ok = False
        try:
            async with self._connect(
                url,
                open_timeout=10,
                close_timeout=2,
                ping_interval=20,
                ping_timeout=20,
                max_size=MAX_WS_MESSAGE_BYTES,
            ) as websocket:
                connected_ok = True
                self.connected = True
                self.store.connected = True
                self.last_error = None
                self.last_connect_at_ms = self._clock()
                logger.info(
                    "Binance WS markPrice connected",
                    extra={"job": "ws_markprice", "context": {"url": url}},
                )
                while not stop_event.is_set():
                    if (
                        self.last_connect_at_ms is not None
                        and self._clock() - self.last_connect_at_ms >= WS_REFRESH_AFTER_MS
                    ):
                        logger.info(
                            "Binance WS proactive refresh after 23h",
                            extra={"job": "ws_markprice"},
                        )
                        break
                    try:
                        raw = await asyncio.wait_for(
                            websocket.recv(),
                            timeout=float(settings_snapshot.ws_stale_sec),
                        )
                    except asyncio.TimeoutError:
                        self.last_error = "stale_timeout"
                        logger.warning(
                            "Binance WS stale; reconnecting",
                            extra={
                                "job": "ws_markprice",
                                "context": {"stale_sec": settings_snapshot.ws_stale_sec},
                            },
                        )
                        break
                    try:
                        await self._handle_raw(raw)
                    except Exception as exc:
                        self.store.last_parse_error = type(exc).__name__
                        logger.warning(
                            "Mark price message ignored",
                            extra={
                                "job": "ws_markprice",
                                "context": {"error": type(exc).__name__},
                            },
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:150]}"
            logger.warning(
                "Binance WS connection error",
                extra={
                    "job": "ws_markprice",
                    "context": {"error": self.last_error},
                },
            )
        finally:
            self.connected = False
            self.store.connected = False
        return connected_ok

    async def run(self, stop_event: asyncio.Event) -> None:
        settings = self._settings_provider()
        backoff = 1.0
        while not stop_event.is_set():
            ok = await self.run_once(stop_event)
            if stop_event.is_set():
                break
            if ok:
                backoff = 1.0
            else:
                self.reconnect_count += 1
            delay = min(backoff, float(settings.ws_reconnect_max_sec))
            delay += self._rng.uniform(0, min(1.0, delay * 0.2))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, float(settings.ws_reconnect_max_sec))


def parse_funding_info(payload: Any) -> dict[str, int]:
    """Map symbol → fundingIntervalHours; bỏ entry thiếu/sai."""
    result: dict[str, int] = {}
    if not isinstance(payload, list):
        return result
    for item in payload:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip().upper()
        hours = _to_int(item.get("fundingIntervalHours"))
        if not symbol or hours is None or hours <= 0:
            continue
        result[symbol] = hours
    return result


class FundingInfoService:
    """`/fapi/v1/fundingInfo` start + 12h; fallback mặc định 8h (không hardcode 4h)."""

    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        gateway: BinanceRestClient,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._gateway = gateway
        self._clock = clock or now_ms
        self._intervals: dict[str, int] = {}
        self.last_refresh_at_ms: int | None = None
        self.last_error: str | None = None

    def interval_hours(self, symbol: str) -> int:
        return self._intervals.get(symbol.upper(), DEFAULT_FUNDING_INTERVAL_HOURS)

    def intervals(self) -> dict[str, int]:
        return dict(self._intervals)

    async def refresh(self) -> int:
        try:
            payload = await self._gateway.get_funding_info()
            parsed = parse_funding_info(payload)
            if not parsed:
                # payload rỗng/lạ: giữ map cũ thay vì xóa về fallback 8h toàn bộ
                self.last_error = "empty_funding_info"
                self.last_refresh_at_ms = self._clock()
                return 0
            self._intervals = parsed
            self.last_refresh_at_ms = self._clock()
            self.last_error = None
            return len(parsed)
        except Exception as exc:
            self.last_error = type(exc).__name__
            logger.warning(
                "fundingInfo refresh failed; giữ map cũ/fallback 8h",
                extra={
                    "job": "funding_info",
                    "context": {"error": type(exc).__name__},
                },
            )
            return 0

    async def refresh_if_due(self) -> int:
        now = self._clock()
        if (
            self.last_refresh_at_ms is not None
            and now - self.last_refresh_at_ms < FUNDING_INFO_REFRESH_MS
        ):
            return len(self._intervals)
        return await self.refresh()
