from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import httpx
import pytest

from app.config import ROOT_DIR, Settings
from app.services.ai_client import OpenCodeClient, AiProviderError
from app.services.analysis import (
    AnalysisRecord,
    SignalContextData,
    SignalContextService,
    SignalContextWorker,
    compute_risk_metrics,
    deterministic_risk,
    parse_ai_json_content,
    validate_ai_brief,
)
from app.services.external_data import (
    CoinMappingContext,
    ExternalDataService,
    MappingResult,
    ProviderResult,
    SnapshotRecord,
)

ENV_EXAMPLE = ROOT_DIR / ".env.example"
NOW = 1_800_000_000_000
SIGNAL_ID = 42


def make_settings(**overrides):
    base = {
        "telegram_chat_id": "chat-test",
        "ai_api_key": "oc_sk_test_secret_key",
        "ai_base_url": "https://go.test",
        "ai_model": "deepseek-v4.1-flash",
        "ai_timeout_sec": 5,
        "enable_ai_analysis": True,
        "enable_signal_context": True,
        "external_data_enabled": True,
        "tg_notify_analysis": False,
    }
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


class FakeRepo:
    def __init__(self, signals: list[SignalContextData] | None = None):
        self.signal = SignalContextData(
            id=SIGNAL_ID, symbol="COLLECTUSDT", base_asset="COLLECT",
            trigger_time=NOW - 60_000, trigger_price=0.036,
            market_cap_usd=45_000_000.0, qv24_usd=1_000_000.0,
            funding_rate=0.0001, basis_pct=0.2, score=70.0,
            chg_5m_pct=5.2, taker_buy_5m=0.72, vol_ratio_5m=18.0,
            leg_duration_min=34,
        )
        self.signals = signals if signals is not None else [self.signal]
        self.context: dict[str, CoinMappingContext] = {
            "COLLECT": CoinMappingContext("COLLECT", "COLLECT", "bsc", "0xabc")
        }
        self.asset_maps: dict[tuple[str, str], MappingResult] = {}
        self.snapshots: list[SnapshotRecord] = []
        self.analyses: dict[int, AnalysisRecord] = {}
        self.notifications: list[dict[str, Any]] = []
        self.core_tables_written: list[str] = []
        self.analysis_calls_today = 0

    async def get_coin_mapping_context(self, base_asset):
        return self.context.get(base_asset, CoinMappingContext(base_asset))

    async def get_asset_map(self, base_asset, provider):
        return self.asset_maps.get((base_asset, provider))

    async def save_asset_map(self, base_asset, provider, mapping, updated_at):
        self.asset_maps[(base_asset, provider)] = mapping

    async def latest_snapshot_by_base(self, base_asset, provider):
        rows = [s for s in self.snapshots if s.base_asset == base_asset and s.provider == provider]
        return max(rows, key=lambda s: (s.fetched_at, s.signal_id)) if rows else None

    async def save_snapshot(self, snapshot):
        self.snapshots = [
            s for s in self.snapshots
            if not (s.signal_id == snapshot.signal_id and s.provider == snapshot.provider)
        ]
        self.snapshots.append(snapshot)

    async def get_signal_context_data(self, signal_id):
        return next((s for s in self.signals if s.id == signal_id), None)

    async def list_signals_missing_context(self, *, since_ms, limit=20):
        ids = {s.signal_id for s in self.snapshots if s.provider == "aggregate"}
        return [s for s in self.signals if s.id not in ids and s.trigger_time >= since_ms][:limit]

    async def get_snapshots(self, signal_id):
        return [s for s in self.snapshots if s.signal_id == signal_id]

    async def get_analysis(self, signal_id):
        return self.analyses.get(signal_id)

    async def save_analysis(self, record):
        self.analyses[record.signal_id] = record

    async def count_analysis_calls_today(self, day_start_ms):
        return self.analysis_calls_today

    async def enqueue_analysis_notification(self, *, signal_id, chat_id, text, expires_at, created_at):
        key = f"ANALYSIS:{signal_id}"
        if any(n["dedupe_key"] == key for n in self.notifications):
            return False
        self.notifications.append(
            {"dedupe_key": key, "kind": "ANALYSIS", "chat_id": chat_id, "text": text, "expires_at": expires_at, "created_at": created_at}
        )
        return True


class FakeAdapter:
    def __init__(self, provider: str, result: ProviderResult | None = None, mapping: MappingResult | None = None, fail=False):
        self.provider = provider
        self.result = result
        self.mapping = mapping or MappingResult("matched", external_id="x", provider_symbol="X")
        self.fail = fail
        self.fetch_calls = 0

    async def resolve(self, context):
        return self.mapping

    async def fetch(self, arg, *, fetched_at=None):
        self.fetch_calls += 1
        if self.fail:
            raise RuntimeError("provider down")
        return self.result or ProviderResult(
            self.provider, "matched", fetched_at or NOW,
            {"provider": self.provider},
            venues=[{"venue": "Binance", "volume_24h_usd": 100.0}] if self.provider == "coinpaprika" else None,
            dex_pools=[{"dex": "pancake", "liquidity_usd": 100.0, "volume_24h_usd": 10.0}] if self.provider == "dexscreener" else None,
        )


def build_service(settings, repo, ai_client=None, *, cp=None, ds=None, clock=None):
    cp = cp or FakeAdapter(
        "coinpaprika",
        ProviderResult(
            "coinpaprika", "matched", NOW,
            {"total_volume_24h_usd": 800.0, "median_price_usd": 0.036, "source": "coinpaprika"},
            venues=[
                {"venue": "Binance", "venue_type": "cex", "volume_24h_usd": 600.0, "volume_share_pct": 75.0},
                {"venue": "MEXC", "venue_type": "cex", "volume_24h_usd": 200.0, "volume_share_pct": 25.0},
            ],
            missing_data=[],
        ),
        mapping=MappingResult("matched", external_id="collect", provider_symbol="COLLECT"),
    )
    ds = ds or FakeAdapter(
        "dexscreener",
        ProviderResult(
            "dexscreener", "matched", NOW,
            {"dex_pool_count": 1, "dex_liquidity_usd": 120_000.0, "dex_volume_24h_usd": 100.0, "median_price_usd": 0.036, "source": "dexscreener"},
            dex_pools=[
                {"dex": "pancakeswap", "pair": "COLLECT/WBNB", "liquidity_usd": 120_000.0, "volume_24h_usd": 100.0, "price_usd": 0.036, "chain_id": "bsc"}
            ],
            missing_data=[],
        ),
        mapping=MappingResult("matched", external_id="0xabc", chain_id="bsc", contract_address="0xabc"),
    )
    ext_limiter = None
    ext_service = ExternalDataService(
        lambda: settings, repo, coinpaprika=cp, dexscreener=ds,
        clock=clock or (lambda: NOW),
    )
    client = ai_client or OpenCodeClient(lambda: settings)
    return SignalContextService(
        lambda: settings, repo, ext_service, ai_client=client, clock=clock or (lambda: NOW)
    )


def test_risk_metrics_and_deterministic_risk_fixture():
    settings = make_settings()
    cp = ProviderResult(
        "coinpaprika", "matched", NOW,
        {"median_price_usd": 0.036},
        venues=[
            {"venue": "Binance", "venue_type": "cex", "volume_24h_usd": 600.0},
            {"venue": "MEXC", "venue_type": "cex", "volume_24h_usd": 200.0},
        ],
    )
    ds = ProviderResult(
        "dexscreener", "matched", NOW,
        {"median_price_usd": 0.037},
        dex_pools=[
            {"dex": "pancakeswap", "liquidity_usd": 120_000.0, "volume_24h_usd": 100.0}
        ],
    )
    rm = compute_risk_metrics(
        binance_volume_24h_usd=1000.0,
        market_cap_usd=50_000_000.0,
        signal_price=0.036,
        provider_results={"coinpaprika": cp, "dexscreener": ds},
    )
    # Binance qv24 (1000) là nguồn chuẩn cho venue Binance (không cộng dồn 600 của CoinPaprika)
    assert rm["total_volume_24h_usd"] == pytest.approx(1300.0)
    assert rm["binance_share_pct"] == pytest.approx(1000.0 / 1300.0 * 100.0)
    assert rm["venues_count"] == 3
    assert rm["hhi"] == pytest.approx(
        (1000 / 1300) ** 2 + (200 / 1300) ** 2 + (100 / 1300) ** 2
    )
    assert rm["top1_venue_share_pct"] == pytest.approx(1000.0 / 1300.0 * 100.0)
    assert rm["dex_liquidity_usd"] == pytest.approx(120_000.0)
    assert rm["dex_pool_count"] == 1
    assert rm["turnover_ratio"] == pytest.approx(1300.0 / 50_000_000.0)
    assert rm["price_divergence_pct"] is not None
    level, score, reasons = deterministic_risk(rm)
    assert level == "MEDIUM"
    assert 50.0 < score < 62.0
    assert reasons
    # Thiếu dữ liệu ngoài → UNKNOWN
    empty = compute_risk_metrics(
        binance_volume_24h_usd=1000.0, market_cap_usd=50_000_000.0, signal_price=0.036,
        provider_results={}, missing_data=["coinpaprika_unmatched"],
    )
    lv, sc, rs = deterministic_risk(empty, missing_data=["coinpaprika_unmatched"])
    assert lv == "UNKNOWN" and 25 <= sc <= 100 and rs


def test_validate_ai_brief_and_parse_content():
    ok_obj = {
        "risk_level": "MEDIUM", "risk_score": 55.5, "summary_vi": "Tóm tắt",
        "reasons": [{"metric": "hhi", "value": 0.4, "interpretation": "tập trung"}],
        "missing_data": [], "confidence": 0.8,
    }
    ok, err, val = validate_ai_brief(ok_obj)
    assert ok is True and err == "" and val["risk_score"] == 55.5
    assert parse_ai_json_content('```json\n{"a":1}\n```') == {"a": 1}
    assert parse_ai_json_content('blah {"a": 2} tail') == {"a": 2}
    assert parse_ai_json_content("") is None
    bad_cases = [
        ({"risk_level": "BAD", "risk_score": 10, "summary_vi": "x", "reasons": [], "confidence": 0.1}, "bad_risk_level"),
        ({"risk_level": "LOW", "risk_score": 101, "summary_vi": "x", "reasons": [], "confidence": 0.1}, "bad_risk_score"),
        ({"risk_level": "LOW", "risk_score": 10, "summary_vi": " ", "reasons": [], "confidence": 0.1}, "empty_summary_vi"),
        ({"risk_level": "LOW", "risk_score": 10, "summary_vi": "x", "reasons": "bad", "confidence": 0.1}, "bad_reasons"),
        ({"risk_level": "LOW", "risk_score": 10, "summary_vi": "x", "reasons": [], "confidence": 2}, "bad_confidence"),
    ]
    for obj, expected in bad_cases:
        ok, err, _ = validate_ai_brief(obj)
        assert ok is False and err == expected


@pytest.mark.asyncio
async def test_service_ai_disabled_skips_and_writes_only_analysis_snapshot():
    settings = make_settings(enable_ai_analysis=False)
    repo = FakeRepo()
    cp = FakeAdapter(
        "coinpaprika",
        ProviderResult("coinpaprika", "matched", NOW, {"median_price_usd": 0.036}, venues=[{"venue": "Binance", "venue_type": "cex", "volume_24h_usd": 600.0}]),
    )
    service = build_service(settings, repo, cp=cp)
    res = await service.process_signal(SIGNAL_ID)
    assert res is not None and res["status"] == "SKIPPED"
    rec = repo.analyses[SIGNAL_ID]
    assert rec.status == "SKIPPED" and rec.provider == "rule_based"
    assert rec.risk_level == res["deterministic_risk_level"]
    assert rec.input_hash and len(rec.input_hash) == 64
    assert repo.core_tables_written == []  # không ghi signals/paper/outcome/settings/notifications
    assert repo.notifications == []
    # Có snapshot aggregate + provider
    providers = {s.provider for s in repo.snapshots}
    assert {"coinpaprika", "dexscreener", "aggregate"} <= providers
    view = await service.build_context_view(SIGNAL_ID)
    assert view["status"] == "ready"
    assert view["risk_metrics"]["deterministic_risk_level"] == res["deterministic_risk_level"]
    assert view["analysis"]["status"] == "SKIPPED"


@pytest.mark.asyncio
async def test_service_ai_enabled_calls_mock_opencode_go_and_followup():
    settings = make_settings(
        enable_ai_analysis=True, tg_notify_analysis=True, telegram_chat_id="-100999"
    )
    repo = FakeRepo()
    repo.notifications.append({"dedupe_key": f"PUMP:{SIGNAL_ID}", "kind": "PUMP", "chat_id": "-100999", "text": "PUMP", "expires_at": NOW + 600_000, "created_at": NOW - 1000})
    seen: list[httpx.Request] = []
    ai_json = {
        "risk_level": "MEDIUM", "risk_score": 55.0,
        "summary_vi": "Thanh khoản DEX mỏng, volume tập trung.",
        "reasons": [{"metric": "hhi", "value": 0.4, "interpretation": "tập trung"}],
        "missing_data": [], "confidence": 0.7,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(ai_json),
                            "reasoning_content": "SECRET_REASONING_SHOULD_BE_IGNORED",
                        }
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "cost": 0.0012},
            },
        )

    client = OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler), clock=lambda: NOW)
    service = build_service(settings, repo, ai_client=client)
    res = await service.process_signal(SIGNAL_ID)
    assert res["status"] == "DONE"
    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == "https://go.test/openai/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer oc_sk_test_secret_key"
    assert req.headers["x-opencode-session"] == f"ses_pumpshort_{SIGNAL_ID}"
    assert req.headers["user-agent"] == "pump-short-radar/1.0"
    body = json.loads(req.content)
    assert body["model"] == "deepseek-v4.1-flash"
    assert body["stream"] is False
    assert body["max_tokens"] == 2048
    assert body["messages"][0]["role"] == "system"
    assert "schema" in body["messages"][0]["content"].lower()
    user_payload = json.loads(body["messages"][1]["content"])
    assert user_payload["signal"]["symbol"] == "COLLECTUSDT"
    assert "risk_metrics" in user_payload
    rec = repo.analyses[SIGNAL_ID]
    assert rec.status == "DONE" and rec.provider == "opencode-go"
    assert rec.risk_level == "MEDIUM" and rec.risk_score == 55.0
    assert rec.summary == ai_json["summary_vi"]
    assert rec.cost_usd == pytest.approx(0.0012)
    assert rec.raw["deterministic_risk_level"] == res["deterministic_risk_level"]
    assert rec.raw["deterministic_risk_score"] == res["deterministic_risk_score"]
    assert "SECRET_REASONING" not in json.dumps(rec.raw)
    assert rec.latency_ms is not None
    # input_hash deterministic
    assert len(rec.input_hash) == 64
    # Follow-up ANALYSIS:{id} dedupe, PUMP cũ giữ nguyên
    kinds = {(n["kind"], n["dedupe_key"]) for n in repo.notifications}
    assert ("PUMP", f"PUMP:{SIGNAL_ID}") in kinds
    assert ("ANALYSIS", f"ANALYSIS:{SIGNAL_ID}") in kinds
    an_note = next(n for n in repo.notifications if n["kind"] == "ANALYSIS")
    assert an_note["chat_id"] == "-100999"
    assert an_note["expires_at"] == NOW + 3_600_000
    assert "PHÂN TÍCH THAM KHẢO" in an_note["text"]
    assert "oc_sk_test_secret_key" not in an_note["text"]
    assert "SECRET_REASONING" not in an_note["text"]


@pytest.mark.asyncio
async def test_service_ai_failures_schema_timeout_auth_cooldown_cap():
    base = make_settings(enable_ai_analysis=True)

    # 1) invalid schema → FAILED, deterministic risk vẫn lưu
    repo = FakeRepo()
    calls = {"n": 0}

    def handler_bad(request):
        calls["n"] += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    svc = build_service(base, repo, ai_client=OpenCodeClient(lambda: base, transport=httpx.MockTransport(handler_bad), clock=lambda: NOW))
    res = await svc.process_signal(SIGNAL_ID)
    assert res["status"] == "FAILED" and calls["n"] == 1
    rec = repo.analyses[SIGNAL_ID]
    assert rec.status == "FAILED" and rec.risk_level == res["deterministic_risk_level"]
    assert "invalid_schema" in rec.raw["ai_error"]

    # 2) timeout/network → FAILED, không leak key
    repo2 = FakeRepo()

    def handler_timeout(request):
        raise httpx.ReadTimeout("slow")

    svc2 = build_service(base, repo2, ai_client=OpenCodeClient(lambda: base, transport=httpx.MockTransport(handler_timeout), clock=lambda: NOW))
    res2 = await svc2.process_signal(SIGNAL_ID)
    assert res2["status"] == "FAILED"
    assert "oc_sk_test_secret_key" not in json.dumps(repo2.analyses[SIGNAL_ID].raw)

    # 3) 401 → FAILED + tạm tắt AI; signal sau không gọi HTTP nữa
    repo3 = FakeRepo(signals=[
        SignalContextData(id=42, symbol="COLLECTUSDT", base_asset="COLLECT", trigger_time=NOW, trigger_price=0.03),
        SignalContextData(id=43, symbol="COLLECTUSDT", base_asset="COLLECT", trigger_time=NOW, trigger_price=0.03),
    ])
    calls3 = {"n": 0}

    def handler_401(request):
        calls3["n"] += 1
        return httpx.Response(401, json={"error": "bad key"})

    svc3 = build_service(base, repo3, ai_client=OpenCodeClient(lambda: base, transport=httpx.MockTransport(handler_401), clock=lambda: NOW))
    assert (await svc3.process_signal(42))["status"] == "FAILED"
    assert (await svc3.process_signal(43))["status"] == "FAILED"
    assert calls3["n"] == 1
    assert "auth" in repo3.analyses[43].raw["kind"]

    # 4) 429 retry-after → cooldown; gọi lại trong cooldown không HTTP; hết cooldown gọi lại được
    repo4 = FakeRepo()
    calls4 = {"n": 0}
    clock = [NOW]

    def handler_429(request):
        calls4["n"] += 1
        return httpx.Response(429, headers={"retry-after": "30"})

    svc4 = build_service(base, repo4, ai_client=OpenCodeClient(lambda: base, transport=httpx.MockTransport(handler_429), clock=lambda: clock[0]), clock=lambda: clock[0])
    assert (await svc4.process_signal(42))["status"] == "FAILED"
    assert calls4["n"] == 1
    clock[0] = NOW + 10_000
    assert (await svc4.process_signal(42))["status"] == "FAILED"
    assert calls4["n"] == 1  # trong cooldown
    clock[0] = NOW + 31_000
    await svc4.process_signal(42)
    assert calls4["n"] == 2

    # 5) daily cap → không HTTP
    repo5 = FakeRepo()
    repo5.analysis_calls_today = 100
    calls5 = {"n": 0}

    def handler_cap(request):
        calls5["n"] += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    svc5 = build_service(base, repo5, ai_client=OpenCodeClient(lambda: base, transport=httpx.MockTransport(handler_cap), clock=lambda: NOW))
    res5 = await svc5.process_signal(42)
    assert res5["status"] == "FAILED" and calls5["n"] == 0
    assert repo5.analyses[42].raw["ai_error"] == "daily_cap"


@pytest.mark.asyncio
async def test_provider_dead_still_saves_missing_context_and_ai_brief_none_alert_unaffected():
    settings = make_settings(enable_ai_analysis=False)
    repo = FakeRepo()
    cp = FakeAdapter("coinpaprika", fail=True)
    ds = FakeAdapter("dexscreener", fail=True)
    service = build_service(settings, repo, cp=cp, ds=ds)
    res = await service.process_signal(SIGNAL_ID)
    assert res["status"] == "SKIPPED"
    assert res["deterministic_risk_level"] == "UNKNOWN"
    view = await service.build_context_view(SIGNAL_ID)
    assert view["status"] == "ready"
    assert view["providers"] and all(p["missing_data"] for p in view["providers"])
    assert view["missing_data"]
    assert repo.core_tables_written == []


@pytest.mark.asyncio
async def test_refresh_rate_limit_5min_and_worker_runs_only_pending_signals():
    settings = make_settings(enable_ai_analysis=False)
    repo = FakeRepo()
    clock = [NOW]
    service = build_service(settings, repo, clock=lambda: clock[0])
    first = await service.refresh_signal(SIGNAL_ID)
    assert not first.get("rate_limited")
    assert repo.analyses[SIGNAL_ID] is not None
    # Lần 2 trong 5' → rate-limited
    again = await service.refresh_signal(SIGNAL_ID)
    assert again.get("rate_limited") is True
    clock[0] += 5 * 60_000
    third = await service.refresh_signal(SIGNAL_ID)
    assert not third.get("rate_limited")

    # Worker chỉ xử lý signal thiếu aggregate; không quét khi tắt context
    repo2 = FakeRepo()
    service2 = build_service(settings, repo2)
    worker = SignalContextWorker(lambda: settings, service2, repo2, clock=lambda: NOW)
    out = await worker.run_once(now_ms_value=NOW)
    assert out["processed"] == 1
    out2 = await worker.run_once(now_ms_value=NOW + 1000)
    assert out2["processed"] == 0
    off = make_settings(enable_signal_context=False)
    worker_off = SignalContextWorker(lambda: off, service2, repo2)
    assert (await worker_off.run_once(now_ms_value=NOW))["skipped"] is True
