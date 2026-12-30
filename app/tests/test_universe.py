from __future__ import annotations

from app.services.universe import (
    evaluate_universe_symbol,
    parse_exchange_info,
    parse_ticker_24h,
)


def _decision(**overrides):
    base = dict(
        market_cap_usd=50_000_000.0,
        qv24_usd=2_000_000.0,
        mcap_min_usd=1_000_000.0,
        mcap_max_usd=500_000_000.0,
        min_qv24_usd=1_000_000.0,
        prev_in_universe=False,
        prev_reason=None,
        prev_hysteresis_count=0,
        mcap_stale=False,
        use_oi_proxy=False,
        oi_notional_usd=None,
        oi_min_usd=300_000.0,
        oi_max_usd=30_000_000.0,
    )
    base.update(overrides)
    return evaluate_universe_symbol(**base)


def test_parse_exchange_info_filters_perp_usdt_coin_index():
    payload = {
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "contractType": "PERPETUAL",
                "quoteAsset": "USDT",
                "marginAsset": "USDT",
                "status": "TRADING",
                "underlyingType": "COIN",
                "pricePrecision": 2,
                "quantityPrecision": 3,
                "onboardDate": 1569398400000,
            },
            {
                "symbol": "BTCDOMUSDT",
                "baseAsset": "BTCDOM",
                "contractType": "PERPETUAL",
                "quoteAsset": "USDT",
                "marginAsset": "USDT",
                "status": "TRADING",
                "underlyingType": "INDEX",
            },
            {
                "symbol": "OLDUSDT",
                "baseAsset": "OLD",
                "contractType": "PERPETUAL",
                "quoteAsset": "USDT",
                "marginAsset": "USDT",
                "status": "SETTLING",
                "underlyingType": "COIN",
            },
            {
                "symbol": "ETHUSDC",
                "baseAsset": "ETH",
                "contractType": "PERPETUAL",
                "quoteAsset": "USDC",
                "marginAsset": "USDC",
                "status": "TRADING",
                "underlyingType": "COIN",
            },
            {
                "symbol": "PEPEUSDT",
                "baseAsset": "1000PEPE",
                "contractType": "PERPETUAL",
                "quoteAsset": "USDT",
                "marginAsset": "USDT",
                "status": "TRADING",
                "underlyingType": "COIN",
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.0000001"},
                    {"filterType": "LOT_SIZE", "stepSize": "1"},
                ],
            },
        ]
    }
    specs = parse_exchange_info(payload)
    assert [s.symbol for s in specs] == ["BTCUSDT", "PEPEUSDT"]
    btc = specs[0]
    assert btc.base_asset == "BTC" and btc.price_precision == 2 and btc.qty_precision == 3
    pepe = specs[1]
    assert pepe.price_precision == 7 and pepe.qty_precision == 0


def test_parse_ticker_24h():
    rows = parse_ticker_24h(
        [
            {"symbol": "BTCUSDT", "quoteVolume": "123.4", "lastPrice": "50000", "priceChangePercent": "-2.5"},
            {"symbol": "bad"},
        ]
    )
    assert rows["BTCUSDT"]["qv24_usd"] == 123.4
    assert rows["BTCUSDT"]["last_price"] == 50000
    assert rows["BTCUSDT"]["price_change_24h_pct"] == -2.5
    assert rows["BAD"]["qv24_usd"] is None


def test_core_entry_strict_thresholds():
    assert _decision().in_universe is True
    assert _decision().universe_reason == "core"
    assert _decision(market_cap_usd=900_000).in_universe is False
    assert _decision(market_cap_usd=600_000_000).in_universe is False
    assert _decision(qv24_usd=500_000).in_universe is False
    assert _decision(market_cap_usd=None).universe_reason == "unknown"


def test_hysteresis_two_consecutive_violations_and_reset():
    first = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=0,
        market_cap_usd=700_000,
    )
    assert first.in_universe is True
    assert first.hysteresis_count == 1
    second = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=1,
        market_cap_usd=700_000,
    )
    assert second.in_universe is False
    assert second.universe_reason == "out_of_range"
    # vi phạm 1 lần rồi hợp lệ lại → reset về 0
    reset = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=1,
        market_cap_usd=20_000_000,
    )
    assert reset.in_universe is True
    assert reset.hysteresis_count == 0
    # over high edge 600M (biên rộng = 500M*1.2)
    over1 = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=0,
        market_cap_usd=600_000_001,
    )
    assert over1.in_universe is True and over1.hysteresis_count == 1
    # stale mcap giữ core, không loại
    stale = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=1,
        market_cap_usd=None,
        mcap_stale=True,
    )
    assert stale.in_universe is True
    assert stale.universe_reason == "core"


def test_hysteresis_percentage_is_config_driven():
    # mặc định ±20%: 700k (<0.8M) là vi phạm
    v20 = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=0,
        market_cap_usd=700_000,
    )
    assert v20.hysteresis_count == 1
    # ±50%: 700k nằm trong biên 0.5M–750M → hợp lệ, reset 0
    v50 = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=1,
        market_cap_usd=700_000,
        mcap_hysteresis_pct=50,
    )
    assert v50.in_universe is True
    assert v50.hysteresis_count == 0


def test_qv_violation_hysteresis_and_min_qv_off():
    v1 = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=0,
        qv24_usd=700_000,
    )
    assert v1.in_universe is True and v1.hysteresis_count == 1
    v2 = _decision(
        prev_in_universe=True,
        prev_reason="core",
        prev_hysteresis_count=1,
        qv24_usd=700_000,
    )
    assert v2.in_universe is False
    off = _decision(
        prev_in_universe=False,
        market_cap_usd=50_000_000,
        qv24_usd=0,
        min_qv24_usd=0,
    )
    assert off.in_universe is True


def test_unknown_watch_oi_proxy_only_when_enabled():
    disabled = _decision(
        market_cap_usd=None,
        qv24_usd=2_000_000,
        use_oi_proxy=False,
        oi_notional_usd=1_000_000,
    )
    assert disabled.in_universe is False
    enabled = _decision(
        market_cap_usd=None,
        qv24_usd=2_000_000,
        use_oi_proxy=True,
        oi_notional_usd=1_000_000,
    )
    assert enabled.in_universe is True
    assert enabled.universe_reason == "unknown_watch"
    assert enabled.mcap_source == "oi_proxy"
    assert enabled.market_cap_usd is None
    too_small = _decision(
        market_cap_usd=None,
        qv24_usd=2_000_000,
        use_oi_proxy=True,
        oi_notional_usd=100_000,
    )
    assert too_small.in_universe is False
