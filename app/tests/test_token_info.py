from __future__ import annotations

import httpx
import pytest

from app.services.token_info import (
    ALPHA_URL,
    SPOT_PRODUCTS_URL,
    BapiClient,
    BapiError,
    build_token_infos,
    multiplier_matches,
    normalize_base_asset,
    parse_alpha_tokens,
    parse_spot_products,
)


def test_normalize_base_asset_explicit_prefixes_and_exceptions():
    assert normalize_base_asset("1000PEPE") == ("PEPE", 1000.0)
    assert normalize_base_asset("1000SHIB") == ("SHIB", 1000.0)
    assert normalize_base_asset("1MBABYDOGE") == ("BABYDOGE", 1_000_000.0)
    assert normalize_base_asset("1000000MOG") == ("MOG", 1_000_000.0)
    for base in ("1INCH", "0G", "2Z", "4"):
        assert normalize_base_asset(base) == (base, 1.0)
    assert normalize_base_asset("BTC") == ("BTC", 1.0)


def test_parse_alpha_and_spot_payloads():
    alpha_payload = {
        "code": "000000",
        "data": [
            {
                "symbol": "COLLECT",
                "name": "Collect",
                "alphaId": "alpha-collect",
                "chainId": "BSC",
                "contractAddress": "0xabc",
                "circulatingSupply": 100_000_000,
                "price": 0.03,
                "listingCex": True,
                "offline": False,
                "fullyDelisted": False,
            },
            {"symbol": "OFF", "offline": True, "price": 1},
            {"symbol": "DEL", "fullyDelisted": True, "price": 1},
        ],
    }
    tokens = parse_alpha_tokens(alpha_payload)
    assert [t["symbol"] for t in tokens] == ["COLLECT"]
    assert tokens[0]["circulating_supply"] == 100_000_000

    spot_payload = {
        "data": [
            {
                "s": "PEPEUSDT",
                "b": "PEPE",
                "q": "USDT",
                "st": "TRADING",
                "c": "0.0000039",
                "cs": "420000000000",
            },
            {"s": "IDUSDT", "q": "USDT", "st": "TRADING", "c": "0.2", "cs": "1613000000"},
            {"s": "OLDUSDT", "q": "USDT", "st": "BREAK", "c": "1", "cs": "1"},
            {"s": "ETHBTC", "q": "BTC", "st": "TRADING", "c": "0.05", "cs": "1"},
            {"s": "NOCSUSDT", "q": "USDT", "st": "TRADING", "c": "1"},
        ]
    }
    products = parse_spot_products(spot_payload)
    assert {p["symbol"] for p in products} == {"PEPEUSDT", "IDUSDT"}
    assert products[0]["circulating_supply"] == 420_000_000_000


def test_multiplier_validation():
    assert multiplier_matches(1000, 0.0039, 0.0000039) is True
    assert multiplier_matches(1000, 0.0000039, 0.0000039) is False
    assert multiplier_matches(1, 0.5, 0.5) is True
    assert multiplier_matches(1, None, 0.5) is True
    assert multiplier_matches(1, 0.5, None) is True
    assert multiplier_matches(0, 0.5, 0.5) is False


def test_build_token_infos_spot_alpha_manual_unknown():
    alpha_payload = {
        "data": [
            {
                "symbol": "COLLECT",
                "alphaId": "alpha-collect",
                "chainId": "BSC",
                "contractAddress": "0xabc",
                "circulatingSupply": 100_000_000,
                "price": 0.03,
                "listingCex": True,
            }
        ]
    }
    spot_payload = {
        "data": [
            {
                "s": "PEPEUSDT",
                "b": "PEPE",
                "q": "USDT",
                "st": "TRADING",
                "c": "0.0000039",
                "cs": "420000000000",
            },
            {
                "s": "BABYDOGEUSDT",
                "b": "BABYDOGE",
                "q": "USDT",
                "st": "TRADING",
                "c": "0.0000002",
                "cs": "1000000000000",
            },
        ]
    }
    infos = build_token_infos(
        alpha_payload=alpha_payload,
        spot_payload=spot_payload,
        futures_bases=["1000PEPE", "1MBABYDOGE", "COLLECT", "UNKNOWN", "MANUAL"],
        mark_prices={
            "1000PEPE": 0.0039,
            "1MBABYDOGE": 0.2,
            "COLLECT": 0.03,
            "UNKNOWN": 2.0,
            "MANUAL": 0.5,
        },
        manual_mcaps={"MANUAL": 12_345_678},
    )
    pepe = infos["1000PEPE"]
    assert pepe.normalized_base == "PEPE"
    assert pepe.contract_multiplier == 1000
    assert pepe.token_source == "spot"
    assert pepe.mcap_source == "binance_spot"
    assert pepe.mcap_price_source == "spot"
    assert pepe.market_cap_usd == pytest.approx(420_000_000_000 * 0.0000039)

    baby = infos["1MBABYDOGE"]
    assert baby.contract_multiplier == 1_000_000
    assert baby.market_cap_usd == pytest.approx(1e12 * 0.0000002)

    collect = infos["COLLECT"]
    assert collect.token_source == "alpha"
    assert collect.token_ref == "alpha-collect"
    assert collect.mcap_source == "binance_alpha"
    assert collect.market_cap_usd == pytest.approx(100_000_000 * 0.03)

    unknown = infos["UNKNOWN"]
    assert unknown.token_source is None
    assert unknown.market_cap_usd is None
    assert unknown.mcap_source == "unknown"
    assert unknown.mcap_price_source == "mark_fallback"
    assert unknown.price_per_token_usd == 2.0

    manual = infos["MANUAL"]
    assert manual.mcap_source == "manual"
    assert manual.market_cap_usd == 12_345_678
    assert manual.mcap_price_source == "manual"


def test_build_token_infos_ambiguous_alpha_and_mismatch():
    alpha_payload = {
        "data": [
            {"symbol": "ABC", "chainId": "BSC", "contractAddress": "0x1", "circulatingSupply": 100, "price": 1},
            {"symbol": "ABC", "chainId": "ETH", "contractAddress": "0x2", "circulatingSupply": 200, "price": 1},
        ]
    }
    infos = build_token_infos(
        alpha_payload=alpha_payload,
        spot_payload={"data": []},
        futures_bases=["ABC"],
        mark_prices={"ABC": 0.5},
    )
    assert infos["ABC"].token_source is None
    assert "ambiguous" in (infos["ABC"].note or "")

    # multiplier mismatch → không map spot sai 1000 lần
    spot_payload = {
        "data": [
            {"s": "PEPEUSDT", "b": "PEPE", "q": "USDT", "st": "TRADING", "c": "0.0000039", "cs": "1000"}
        ]
    }
    mismatch = build_token_infos(
        alpha_payload={"data": []},
        spot_payload=spot_payload,
        futures_bases=["1000PEPE"],
        mark_prices={"1000PEPE": 0.0000039},
    )["1000PEPE"]
    assert mismatch.token_source is None
    assert mismatch.market_cap_usd is None


@pytest.mark.asyncio
async def test_bapi_client_uses_endpoints_and_retries():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url).startswith(ALPHA_URL):
            return httpx.Response(200, json={"data": [{"symbol": "A"}]})
        if str(request.url).startswith(SPOT_PRODUCTS_URL):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    client = BapiClient(transport=httpx.MockTransport(handler), max_retries=0)
    assert (await client.fetch_alpha_list())["data"][0]["symbol"] == "A"
    assert (await client.fetch_spot_products())["data"] == []
    assert len(calls) == 2

    bad = BapiClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="down")),
        max_retries=1,
    )
    with pytest.raises(BapiError):
        await bad.fetch_alpha_list()
