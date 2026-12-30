"""Snapshot JSON cho /api/symbols và /api/live (P1-D)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.binance.ws import MarkPrice


def symbol_to_dict(row: Any) -> dict[str, Any]:
    return {
        "symbol": row.symbol,
        "base_asset": row.base_asset,
        "status": row.status,
        "price_precision": row.price_precision,
        "qty_precision": row.qty_precision,
        "onboard_date": row.onboard_date,
        "token_source": row.token_source,
        "token_ref": row.token_ref,
        "chain_id": row.chain_id,
        "contract_address": row.contract_address,
        "market_cap_usd": row.market_cap_usd,
        "circulating_supply": row.circulating_supply,
        "manual_mcap_usd": row.manual_mcap_usd,
        "mcap_source": row.mcap_source,
        "mcap_price_source": row.mcap_price_source,
        "mcap_stale": bool(row.mcap_stale),
        "mcap_updated_at": row.mcap_updated_at,
        "qv24_usd": row.qv24_usd,
        "price_change_24h_pct": row.price_change_24h_pct,
        "last_price": row.last_price,
        "in_universe": bool(row.in_universe),
        "universe_reason": row.universe_reason,
        "hysteresis_count": row.hysteresis_count,
        "updated_at": row.updated_at,
    }


def build_live_snapshot(
    rows: list[Any],
    live_prices: Mapping[str, MarkPrice] | None = None,
    *,
    tiers: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    live_prices = live_prices or {}
    tiers = tiers or {}
    items: list[dict[str, Any]] = []
    for row in rows:
        live = live_prices.get(row.symbol)
        mark = live.mark if live is not None else None
        price = mark if mark is not None else row.last_price
        items.append(
            {
                "symbol": row.symbol,
                "price": price,
                "mark": mark,
                "index": live.index if live is not None else None,
                "funding": live.funding_rate if live is not None else None,
                "basis_pct": live.basis_pct if live is not None else None,
                "next_funding": live.next_funding_time_ms if live is not None else None,
                "live_ts": live.ts_ms if live is not None else None,
                "last_price": row.last_price,
                "qv24_usd": row.qv24_usd,
                "price_change_24h_pct": row.price_change_24h_pct,
                "market_cap_usd": row.market_cap_usd,
                "mcap_source": row.mcap_source,
                "mcap_price_source": row.mcap_price_source,
                "in_universe": bool(row.in_universe),
                "universe_reason": row.universe_reason,
                "tier": tiers.get(row.symbol),
                "updated_at": row.updated_at,
            }
        )
    return items
