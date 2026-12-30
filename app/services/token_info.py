"""Token info từ Binance web BAPI (Alpha + spot supply) → market cap (P1-B3..B5).

- Không dùng nguồn ngoài Binance; BAPI là endpoint web công khai, không SLA.
- Cache payload/snapshot vào token_info_cache để restart/BAPI lỗi vẫn map được.
- Không cắt tiền tố số mù mò: chỉ 1000/1M/1000000, giữ 1INCH/0G/2Z/4 = 1.
- Đối chiếu giá futures/spot (hoặc Alpha) ≈ contract_multiplier trước khi map.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import CoinMapping, Symbol, TokenInfoCache

logger = logging.getLogger(__name__)

ALPHA_URL = (
    "https://www.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/"
    "cex/alpha/all/token/list"
)
SPOT_PRODUCTS_URL = (
    "https://www.binance.com/bapi/asset/v2/public/asset-service/product/"
    "get-products?includeEtf=true"
)
BAPI_TIMEOUT_SEC = 20.0
MULTIPLIER_EXCEPTIONS = {"1INCH", "0G", "2Z", "4"}
MULTIPLIER_TOLERANCE = 0.20


def now_ms() -> int:
    return int(time.time() * 1000)


def normalize_base_asset(base_asset: str) -> tuple[str, float]:
    """Trả (normalized_base, contract_multiplier) theo quy tắc tường minh."""
    base = (base_asset or "").strip().upper()
    if not base:
        return "", 1.0
    if base in MULTIPLIER_EXCEPTIONS:
        return base, 1.0
    if base.startswith("1000000") and len(base) > 7:
        return base[7:], 1_000_000.0
    if base.startswith("1M") and len(base) > 2:
        return base[2:], 1_000_000.0
    if base.startswith("1000") and len(base) > 4:
        return base[4:], 1000.0
    return base, 1.0


def multiplier_matches(
    multiplier: float,
    futures_mark: float | None,
    token_price: float | None,
    *,
    tolerance: float = MULTIPLIER_TOLERANCE,
) -> bool:
    """Đối chiếu mark_futures / giá_token ≈ multiplier; thiếu giá → không chặn."""
    if multiplier <= 0:
        return False
    if futures_mark is None or token_price is None:
        return True
    if futures_mark <= 0 or token_price <= 0:
        return False
    ratio = futures_mark / token_price
    low = multiplier * (1.0 - tolerance)
    high = multiplier * (1.0 + tolerance)
    return low <= ratio <= high


def _extract_list(payload: Any) -> list[dict[str, Any]]:
    data: Any = payload
    if isinstance(payload, dict):
        data = payload.get("data", payload)
        if isinstance(data, dict):
            for key in ("list", "tokens", "items", "data", "rows"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if result == result else None  # loại NaN
    except (TypeError, ValueError):
        return None


def parse_alpha_tokens(payload: Any) -> list[dict[str, Any]]:
    """Chuẩn hóa token Alpha; lọc offline/fullyDelisted."""
    tokens: list[dict[str, Any]] = []
    for raw in _extract_list(payload):
        if raw.get("offline") is True or raw.get("fullyDelisted") is True:
            continue
        symbol = str(raw.get("symbol") or raw.get("name") or "").strip().upper()
        if not symbol:
            continue
        tokens.append(
            {
                "symbol": symbol,
                "name": str(raw.get("name") or ""),
                "alpha_id": raw.get("alphaId") or raw.get("id") or symbol,
                "chain_id": raw.get("chainId") or raw.get("chain"),
                "contract_address": raw.get("contractAddress")
                or raw.get("contract_address"),
                "circulating_supply": _parse_float(
                    raw.get("circulatingSupply") or raw.get("circulating_supply")
                ),
                "total_supply": _parse_float(raw.get("totalSupply")),
                "price": _parse_float(raw.get("price")),
                "market_cap": _parse_float(raw.get("marketCap")),
                "listing_cex": bool(raw.get("listingCex") is True),
                "offline": False,
                "fully_delisted": False,
            }
        )
    return tokens


def parse_spot_products(payload: Any) -> list[dict[str, Any]]:
    """Chuẩn hóa spot asset products (q=USDT, st=TRADING, có cs)."""
    products: list[dict[str, Any]] = []
    for raw in _extract_list(payload):
        symbol = str(raw.get("s") or raw.get("symbol") or "").strip().upper()
        quote = str(raw.get("q") or raw.get("quoteAsset") or "").strip().upper()
        status = str(raw.get("st") or raw.get("status") or "TRADING").strip().upper()
        if not symbol:
            continue
        if quote and quote != "USDT":
            continue
        if status != "TRADING":
            continue
        if not symbol.endswith("USDT"):
            continue
        base = str(raw.get("b") or raw.get("baseAsset") or symbol[:-4]).strip().upper()
        cs = _parse_float(raw.get("cs") or raw.get("circulatingSupply"))
        price = _parse_float(raw.get("c") or raw.get("lastPrice"))
        if cs is None or price is None:
            continue
        products.append(
            {
                "symbol": symbol,
                "base": base,
                "quote": "USDT",
                "status": "TRADING",
                "price": price,
                "circulating_supply": cs,
            }
        )
    return products


@dataclass(slots=True)
class TokenInfo:
    base_asset: str
    normalized_base: str
    token_source: str | None
    token_ref: str | None
    chain_id: str | None
    contract_address: str | None
    contract_multiplier: float
    circulating_supply: float | None
    price_per_token_usd: float | None
    market_cap_usd: float | None
    mcap_source: str
    mcap_price_source: str | None
    note: str | None = None


def _select_alpha_token(
    normalized: str, alpha_tokens: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, str | None]:
    candidates = [t for t in alpha_tokens if t["symbol"] == normalized]
    if not candidates:
        return None, None
    if len(candidates) == 1:
        return candidates[0], None
    cex = [t for t in candidates if t.get("listing_cex")]
    if len(cex) == 1:
        return cex[0], None
    # Nhiều ứng viên cùng ticker khác chain: ưu tiên listingCex nếu duy nhất,
    # còn lại đánh dấu ambiguous và chờ map tay.
    return None, f"ambiguous alpha candidates: {len(candidates)}"


def build_token_infos(
    *,
    alpha_payload: Any,
    spot_payload: Any,
    futures_bases: Iterable[str],
    mark_prices: Mapping[str, float | None] | None = None,
    manual_mcaps: Mapping[str, float | None] | None = None,
) -> dict[str, TokenInfo]:
    """Hàm thuần: tính token info/mcap cho các base_asset futures."""
    alpha_tokens = parse_alpha_tokens(alpha_payload)
    spot_products = parse_spot_products(spot_payload)
    spot_index: dict[str, dict[str, Any]] = {}
    for item in spot_products:
        normalized, _ = normalize_base_asset(item["base"])
        if item["circulating_supply"] is not None and item["price"] is not None:
            # nếu trùng base, giữ bản có cs/price hợp lệ đầu tiên
            spot_index.setdefault(normalized, item)
    mark_prices = mark_prices or {}
    manual_mcaps = manual_mcaps or {}

    result: dict[str, TokenInfo] = {}
    for raw_base in dict.fromkeys(futures_bases):
        base = raw_base.strip().upper()
        normalized, multiplier = normalize_base_asset(base)
        mark = _parse_float(mark_prices.get(base))
        manual = _parse_float(manual_mcaps.get(base))
        note: str | None = None
        chosen_source: str | None = None
        token_ref: str | None = None
        chain_id: str | None = None
        contract_address: str | None = None
        supply: float | None = None
        token_price: float | None = None
        price_source: str | None = None

        alpha_token, alpha_note = _select_alpha_token(normalized, alpha_tokens)
        if alpha_note:
            note = alpha_note
        spot = spot_index.get(normalized)
        spot_ok = bool(
            spot
            and spot.get("price")
            and spot.get("circulating_supply") is not None
            and multiplier_matches(multiplier, mark, spot.get("price"))
        )
        alpha_price = (
            _parse_float(alpha_token.get("price")) if alpha_token else None
        )
        alpha_ok = bool(
            alpha_token
            and alpha_token.get("circulating_supply") is not None
            and multiplier_matches(multiplier, mark, alpha_price)
        )
        if alpha_token and not alpha_ok and alpha_price is not None:
            note = note or "alpha price/multiplier mismatch"

        if spot and spot_ok:
            chosen_source = "spot"
            token_ref = str(spot["symbol"])
            supply = _parse_float(spot.get("circulating_supply"))
            token_price = _parse_float(spot.get("price"))
            price_source = "spot"
        elif alpha_token and alpha_ok:
            chosen_source = "alpha"
            token_ref = str(alpha_token.get("alpha_id") or alpha_token["symbol"])
            supply = _parse_float(alpha_token.get("circulating_supply"))
            token_price = alpha_price
            price_source = "alpha"
        elif mark is not None and mark > 0:
            token_price = mark / multiplier
            price_source = "mark_fallback"

        if alpha_token:
            chain_id = alpha_token.get("chain_id")
            contract_address = alpha_token.get("contract_address")

        if manual is not None:
            market_cap = manual
            mcap_source = "manual"
            price_source = "manual"
        elif supply is not None and token_price is not None and token_price > 0:
            market_cap = supply * token_price
            mcap_source = (
                "binance_spot" if chosen_source == "spot" else "binance_alpha"
            )
        else:
            market_cap = None
            mcap_source = "unknown"

        result[base] = TokenInfo(
            base_asset=base,
            normalized_base=normalized,
            token_source=chosen_source,
            token_ref=token_ref,
            chain_id=chain_id,
            contract_address=contract_address,
            contract_multiplier=multiplier,
            circulating_supply=supply,
            price_per_token_usd=token_price,
            market_cap_usd=market_cap,
            mcap_source=mcap_source,
            mcap_price_source=price_source,
            note=note,
        )
    return result


class BapiError(RuntimeError):
    pass


class BapiClient:
    """Client BAPI Binance web công khai; limiter riêng, timeout 20s, không tính weight fapi."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = BAPI_TIMEOUT_SEC,
        max_retries: int = 2,
    ) -> None:
        self._transport = transport
        self._timeout = timeout
        self._max_retries = max_retries
        self._lock = asyncio.Semaphore(1)

    async def _get(self, url: str) -> Any:
        kwargs: dict[str, Any] = {
            "timeout": self._timeout,
            "follow_redirects": True,
            "headers": {"User-Agent": "pump-short-radar/1.0"},
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        last_exc: Exception | None = None
        async with self._lock:
            for attempt in range(self._max_retries + 1):
                try:
                    async with httpx.AsyncClient(**kwargs) as client:
                        response = await client.get(url)
                    if response.status_code == 429 or response.status_code >= 500:
                        raise BapiError(f"HTTP {response.status_code}")
                    if response.status_code >= 400:
                        raise BapiError(f"HTTP {response.status_code}")
                    return response.json()
                except Exception as exc:
                    last_exc = exc
                    if attempt < self._max_retries:
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
            raise BapiError(f"{type(last_exc).__name__}: {str(last_exc)[:200]}")

    async def fetch_alpha_list(self) -> Any:
        return await self._get(ALPHA_URL)

    async def fetch_spot_products(self) -> Any:
        return await self._get(SPOT_PRODUCTS_URL)


class TokenInfoService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        session_factory: async_sessionmaker[AsyncSession],
        *,
        bapi_client: BapiClient | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._session_factory = session_factory
        self._bapi = bapi_client or BapiClient()
        self._clock = clock or now_ms

    async def _load_cache(
        self, session: AsyncSession, source: str
    ) -> TokenInfoCache | None:
        return await session.get(TokenInfoCache, source)

    async def refresh(
        self, *, force: bool = False, mark_prices: Mapping[str, float | None] | None = None
    ) -> dict[str, Any]:
        settings = self._settings_provider()
        now = self._clock()
        async with self._session_factory() as session:
            symbols = (await session.execute(select(Symbol))).scalars().all()
            alpha_cache = await self._load_cache(session, "alpha_list")
            spot_cache = await self._load_cache(session, "asset_products")
            latest = max(
                [
                    c.fetched_at
                    for c in (alpha_cache, spot_cache)
                    if c is not None and c.fetched_at is not None and c.ok
                ]
                or [0]
            )
            refresh_ms = settings.token_info_refresh_min * 60_000
            if not force and latest and now - latest < refresh_ms:
                return {"updated": 0, "skipped": True, "fetched_at": latest}

            async def fetch_one(source: str, fn: Any, old: TokenInfoCache | None) -> tuple[Any, bool, str | None]:
                try:
                    payload = await fn()
                    return payload, True, None
                except Exception as exc:
                    if (
                        old is not None
                        and old.payload is not None
                        and old.fetched_at is not None
                        and now - old.fetched_at <= 24 * 60 * 60 * 1000
                    ):
                        return old.payload, False, type(exc).__name__
                    return None, False, type(exc).__name__

            alpha_payload, alpha_ok, alpha_err = await fetch_one(
                "alpha_list", self._bapi.fetch_alpha_list, alpha_cache
            )
            spot_payload, spot_ok, spot_err = await fetch_one(
                "asset_products", self._bapi.fetch_spot_products, spot_cache
            )
            for source, payload, ok, err, old in (
                ("alpha_list", alpha_payload, alpha_ok, alpha_err, alpha_cache),
                ("asset_products", spot_payload, spot_ok, spot_err, spot_cache),
            ):
                row = old or TokenInfoCache(source=source)
                if row.fetched_at is None or ok:
                    row.fetched_at = now
                row.ok = bool(ok)
                row.error = err
                if payload is not None:
                    row.payload = payload
                # metadata nhỏ phục vụ debug
                row.payload_meta = {
                    "source": source,
                    "ok": bool(ok),
                    "fetched_at": row.fetched_at,
                    "alpha_count": len(parse_alpha_tokens(alpha_payload)) if source == "alpha_list" and alpha_payload is not None else None,
                    "spot_count": len(parse_spot_products(spot_payload)) if source == "asset_products" and spot_payload is not None else None,
                }
                if old is None:
                    session.add(row)
            if alpha_payload is None and spot_payload is None:
                # BAPI lỗi hoàn toàn: vẫn áp manual_mcap_usd, đánh dấu stale,
                # không ghi đè mcap cache cũ bằng unknown.
                for sym in symbols:
                    if sym.manual_mcap_usd is not None:
                        sym.market_cap_usd = sym.manual_mcap_usd
                        sym.mcap_source = "manual"
                        sym.mcap_price_source = "manual"
                    sym.mcap_stale = True
                    sym.updated_at = now
                await session.commit()
                return {"updated": len(symbols), "skipped": False, "error": "both BAPI failed"}

            bases = [s.base_asset for s in symbols]
            manual = {s.base_asset: s.manual_mcap_usd for s in symbols if s.manual_mcap_usd is not None}
            # live_store.mark_prices() key theo symbol (1000PEPEUSDT), còn build_token_infos
            # cần key theo base_asset (1000PEPE) → map lại theo symbols.
            marks_by_base: dict[str, float | None] = {}
            for s in symbols:
                mark = (mark_prices or {}).get(s.symbol)
                if mark is None:
                    mark = (mark_prices or {}).get(s.base_asset)
                marks_by_base[s.base_asset] = mark
            infos = build_token_infos(
                alpha_payload=alpha_payload,
                spot_payload=spot_payload,
                futures_bases=bases,
                mark_prices=marks_by_base,
                manual_mcaps=manual,
            )
            updated = 0
            for sym in symbols:
                info = infos.get(sym.base_asset.upper())
                if info is None:
                    continue
                sym.token_source = info.token_source
                sym.token_ref = info.token_ref
                sym.chain_id = info.chain_id
                sym.contract_address = info.contract_address
                sym.circulating_supply = info.circulating_supply
                sym.market_cap_usd = info.market_cap_usd
                sym.mcap_source = info.mcap_source
                sym.mcap_price_source = info.mcap_price_source
                sym.mcap_stale = not (alpha_ok and spot_ok)
                sym.mcap_updated_at = now
                sym.updated_at = now
                mapping = await session.get(CoinMapping, sym.base_asset)
                if info.token_source is not None:
                    if mapping is None:
                        mapping = CoinMapping(base_asset=sym.base_asset)
                        session.add(mapping)
                    mapping.normalized_base = info.normalized_base
                    mapping.token_source = info.token_source
                    mapping.token_ref = info.token_ref
                    mapping.chain_id = info.chain_id
                    mapping.contract_address = info.contract_address
                    mapping.contract_multiplier = info.contract_multiplier
                    mapping.note = info.note
                    mapping.updated_at = now
                updated += 1
            await session.commit()
            return {
                "updated": updated,
                "skipped": False,
                "alpha_ok": alpha_ok,
                "spot_ok": spot_ok,
                "alpha_error": alpha_err,
                "spot_error": spot_err,
                "fetched_at": now,
            }
