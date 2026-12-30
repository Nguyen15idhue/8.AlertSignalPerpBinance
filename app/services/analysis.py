"""Phân tích rủi ro tất định + AI brief sau tín hiệu (P6-05/06/07/08).

- Chỉ đọc snapshot external + metrics Binance của signal; không đổi signal/alert/paper/outcome.
- Kết quả gồm external_snapshot provider='aggregate' (risk_metrics) + signal_analysis
  (risk_level/score tất định; AI brief DONE/SKIPPED/FAILED nếu bật ENABLE_AI_ANALYSIS).
- Telegram follow-up ANALYSIS:{signal_id} mặc định tắt (TG_NOTIFY_ANALYSIS=false),
  không chặn/không thay alert PUMP.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import (
    CoinMapping,
    ExternalSnapshot,
    Notification,
    PaperTrade,
    Signal,
    SignalAnalysis,
)
from app.services.ai_client import (
    ANALYSIS_SESSION_PREFIX,
    AiProviderError,
    OpenCodeClient,
)
from app.services.external_data import (
    PROVIDER_AGGREGATE,
    SnapshotRecord,
    SqlExternalRepository,
)

logger = logging.getLogger(__name__)

DAY_MS = 86_400_000
ANALYSIS_TTL_MS = 3_600_000
CONTEXT_WINDOW_MS = 24 * 3_600_000
REFRESH_MIN_INTERVAL_MS = 5 * 60_000
HHI_HIGH = 0.50
HHI_MEDIUM = 0.35
TOP1_HIGH = 70.0
TOP1_MEDIUM = 50.0
DEX_LIQ_LOW = 50_000.0
DEX_LIQ_MEDIUM = 200_000.0
RISK_PROMPT_VERSION_FALLBACK = "v1"
ANALYSIS_MAX_TOKENS = 2048
SYSTEM_BRIEF_PROMPT = (
    "Bạn là trợ lý phân tích rủi ro sau tín hiệu pump ngắn của Pump-Short Radar. "
    "Chỉ dựa trên JSON dữ liệu được cung cấp (metrics Binance + snapshot sàn/DEX + risk metrics tất định), "
    "KHÔNG bịa số liệu, KHÔNG đưa ra khuyến nghị đặt lệnh thật, KHÔNG thay đổi alert/paper/outcome. "
    "Giữ summary_vi ngắn gọn (2–3 câu), reasons tối đa 4 mục ngắn. "
    "Trả lời đúng một JSON object theo schema: "
    '{"risk_level":"LOW|MEDIUM|HIGH|UNKNOWN","risk_score":0..100,'
    '"summary_vi":"tóm tắt tiếng Việt ngắn gọn",'
    '"reasons":[{"metric":"...","value":"...","interpretation":"..."}],'
    '"missing_data":["..."],"confidence":0..1}. '
    "Không viết chữ ngoài JSON."
)


def now_ms() -> int:
    return int(time.time() * 1000)


def derive_base_asset(symbol: str) -> str:
    sym = (symbol or "").strip().upper()
    if sym.endswith("USDT") and len(sym) > 4:
        return sym[:-4]
    return sym


@dataclass(slots=True)
class SignalContextData:
    id: int
    symbol: str
    base_asset: str
    trigger_time: int
    trigger_price: float
    market_cap_usd: float | None = None
    qv24_usd: float | None = None
    funding_rate: float | None = None
    basis_pct: float | None = None
    score: float | None = None
    chg_5m_pct: float | None = None
    taker_buy_5m: float | None = None
    vol_ratio_5m: float | None = None
    leg_duration_min: int | None = None
    contract_multiplier: float = 1.0


@dataclass(slots=True)
class AnalysisRecord:
    signal_id: int
    created_at: int
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    input_hash: str | None = None
    risk_level: str | None = None
    risk_score: float | None = None
    summary: str | None = None
    reasons: list[dict[str, Any]] | None = None
    missing_data: list[str] | None = None
    raw: dict[str, Any] | None = None
    status: str = "SKIPPED"
    latency_ms: int | None = None
    cost_usd: float | None = None


def compute_risk_metrics(
    *,
    binance_volume_24h_usd: float | None,
    market_cap_usd: float | None,
    signal_price: float | None,
    provider_results: Mapping[str, Any],
    missing_data: Sequence[str] = (),
) -> dict[str, Any]:
    """Tính metrics rủi ro tất định từ snapshot providers + metrics Binance."""
    venues: list[dict[str, Any]] = []
    price_points: list[float] = []
    dex_liquidity = 0.0
    dex_volume = 0.0
    dex_pool_count = 0
    sources_ok = 0
    sources_failed = 0
    stale = False

    def _venue_type(name: str) -> str:
        low = (name or "").lower()
        return "dex" if any(k in low for k in ("dex", "swap", "uni", "pancake")) else "cex"

    for provider, pr in provider_results.items():
        if provider == PROVIDER_AGGREGATE:
            continue
        summary = getattr(pr, "summary", None) or {}
        status = getattr(pr, "match_status", "unmatched")
        if summary.get("stale"):
            stale = True
        has_market_data = bool(
            getattr(pr, "venues", None)
            or getattr(pr, "dex_pools", None)
        )
        if any(str(x).startswith("provider_error") for x in (getattr(pr, "missing_data", None) or [])):
            sources_failed += 1
            continue
        if status == "matched" and has_market_data:
            sources_ok += 1
        elif status != "matched" or not has_market_data:
            # Provider matched mapping nhưng không có venue/pool dữ liệu thật → không tính nguồn OK.
            sources_failed += 1
            continue
        if getattr(pr, "venues", None):
            for v in pr.venues:
                vol = float(v.get("volume_24h_usd") or 0.0)
                if vol <= 0:
                    continue
                venues.append(
                    {
                        "venue": str(v.get("venue") or ""),
                        "venue_type": str(v.get("venue_type") or _venue_type(str(v.get("venue") or ""))),
                        "volume_24h_usd": vol,
                    }
                )
            p = summary.get("median_price_usd")
            if isinstance(p, (int, float)) and p > 0:
                price_points.append(float(p))
        if provider == "dexscreener" or getattr(pr, "dex_pools", None):
            pools = getattr(pr, "dex_pools", None) or []
            dex_pool_count = len(pools)
            dex_liquidity = sum(float(x.get("liquidity_usd") or 0.0) for x in pools)
            dex_volume = sum(float(x.get("volume_24h_usd") or 0.0) for x in pools)
            p = summary.get("median_price_usd")
            if isinstance(p, (int, float)) and p > 0:
                price_points.append(float(p))
            # Gộp DEX pools theo dex thành venue type dex
            by_dex: dict[str, float] = {}
            for x in pools:
                key = str(x.get("dex") or "dex")
                by_dex[key] = by_dex.get(key, 0.0) + float(x.get("volume_24h_usd") or 0.0)
            for dex, vol in by_dex.items():
                if vol > 0:
                    venues.append({"venue": dex, "venue_type": "dex", "volume_24h_usd": vol})

    # gộp trùng tên venue (không phân biệt hoa thường) để tránh cộng đôi DEX
    merged: dict[str, dict[str, Any]] = {}
    for v in venues:
        key = v["venue"].strip().lower()
        if not key:
            continue
        if key not in merged:
            merged[key] = dict(v)
        else:
            merged[key]["volume_24h_usd"] += v["volume_24h_usd"]

    binance_vol = float(binance_volume_24h_usd or 0.0)
    if binance_vol > 0:
        merged["binance"] = {
            "venue": "Binance",
            "venue_type": "cex",
            "volume_24h_usd": binance_vol,
        }
    total = sum(float(v["volume_24h_usd"]) for v in merged.values())
    shares = []
    for v in merged.values():
        share = float(v["volume_24h_usd"]) / total * 100.0 if total > 0 else 0.0
        shares.append(
            {
                "venue": v["venue"],
                "venue_type": v["venue_type"],
                "volume_24h_usd": float(v["volume_24h_usd"]),
                "volume_share_pct": share,
            }
        )
    shares.sort(key=lambda x: x["volume_share_pct"], reverse=True)
    binance_share = (
        binance_vol / total * 100.0 if total > 0 and binance_vol > 0 else 0.0
    )
    cex_share = sum(s["volume_share_pct"] for s in shares if s["venue_type"] == "cex")
    dex_share = sum(s["volume_share_pct"] for s in shares if s["venue_type"] == "dex")
    hhi = sum((s["volume_share_pct"] / 100.0) ** 2 for s in shares)
    top1 = shares[0]["volume_share_pct"] if shares else 0.0
    top3 = sum(s["volume_share_pct"] for s in shares[:3])
    turnover = (
        total / market_cap_usd
        if total > 0 and market_cap_usd is not None and market_cap_usd > 0
        else None
    )
    median_external_price = None
    if price_points:
        ordered = sorted(price_points)
        mid = len(ordered) // 2
        median_external_price = (
            ordered[mid]
            if len(ordered) % 2
            else (ordered[mid - 1] + ordered[mid]) / 2.0
        )
    price_divergence = None
    if (
        median_external_price is not None
        and median_external_price > 0
        and signal_price is not None
        and signal_price > 0
    ):
        price_divergence = (
            (float(signal_price) / median_external_price - 1.0) * 100.0
        )
    missing = list(dict.fromkeys(str(x) for x in missing_data))
    data_quality = {
        "sources_ok": sources_ok,
        "sources_failed": sources_failed,
        "stale": stale,
        "match_status": "matched" if sources_ok > 0 else "unmatched",
        "missing_fields": missing,
    }
    return {
        "total_volume_24h_usd": total,
        "binance_volume_24h_usd": binance_vol,
        "binance_share_pct": binance_share,
        "cex_share_pct": cex_share,
        "dex_share_pct": dex_share,
        "venues_count": len(shares),
        "venues": shares,
        "top1_venue_share_pct": top1,
        "top3_venue_share_pct": top3,
        "hhi": hhi,
        "dex_liquidity_usd": dex_liquidity if dex_pool_count else None,
        "dex_volume_24h_usd": dex_volume if dex_pool_count else None,
        "dex_pool_count": dex_pool_count,
        "turnover_ratio": turnover,
        "price_divergence_pct": price_divergence,
        "median_external_price_usd": median_external_price,
        "data_quality": data_quality,
    }


def deterministic_risk(
    risk_metrics: Mapping[str, Any], *, missing_data: Sequence[str] = ()
) -> tuple[str, float, list[dict[str, Any]]]:
    """Rule-based risk tier/score/reasons. UNKNOWN nếu không có dữ liệu ngoài."""
    dq = risk_metrics.get("data_quality") or {}
    sources_ok = int(dq.get("sources_ok") or 0)
    if sources_ok == 0:
        score = min(100.0, 25.0 + min(10, len(missing_data) * 2))
        return (
            "UNKNOWN",
            round(score, 2),
            [
                {
                    "metric": "data_quality.sources_ok",
                    "value": 0,
                    "interpretation": "Không có nguồn ngoài khả dụng; chỉ dùng dữ liệu Binance.",
                }
            ],
        )
    hhi = float(risk_metrics.get("hhi") or 0.0)
    top1 = float(risk_metrics.get("top1_venue_share_pct") or 0.0)
    venues_count = int(risk_metrics.get("venues_count") or 0)
    dex_liq = risk_metrics.get("dex_liquidity_usd")
    missing_pen = min(10.0, len(missing_data) * 2.0)
    concentration = hhi * 40.0
    top1_part = max(0.0, min(1.0, (top1 - 20.0) / 80.0)) * 25.0
    venues_pen = 15.0 if venues_count <= 2 else (8.0 if venues_count <= 3 else 0.0)
    if dex_liq is None or float(dex_liq) < DEX_LIQ_LOW:
        dex_pen = 10.0
    elif float(dex_liq) < DEX_LIQ_MEDIUM:
        dex_pen = 5.0
    else:
        dex_pen = 0.0
    score = round(
        max(0.0, min(100.0, concentration + top1_part + venues_pen + dex_pen + missing_pen)),
        2,
    )
    reasons: list[dict[str, Any]] = []
    if hhi >= HHI_MEDIUM:
        reasons.append(
            {
                "metric": "hhi",
                "value": round(hhi, 4),
                "interpretation": "Volume tập trung ở ít sàn.",
            }
        )
    if top1 >= TOP1_MEDIUM:
        reasons.append(
            {
                "metric": "top1_venue_share_pct",
                "value": round(top1, 2),
                "interpretation": "Một sàn chiếm tỷ trọng volume lớn.",
            }
        )
    if venues_count <= 3:
        reasons.append(
            {
                "metric": "venues_count",
                "value": venues_count,
                "interpretation": "Ít sàn giao dịch.",
            }
        )
    if dex_pen > 0:
        reasons.append(
            {
                "metric": "dex_liquidity_usd",
                "value": dex_liq,
                "interpretation": "Thanh khoản DEX mỏng hoặc thiếu.",
            }
        )
    if missing_data:
        reasons.append(
            {
                "metric": "missing_data",
                "value": len(missing_data),
                "interpretation": "Thiếu dữ liệu ngoài một phần.",
            }
        )
    if score >= 60.0:
        tier = "HIGH"
    elif score >= 35.0:
        tier = "MEDIUM"
    else:
        tier = "LOW"
    return tier, score, reasons


def validate_ai_brief(obj: Any) -> tuple[bool, str, dict[str, Any] | None]:
    if not isinstance(obj, dict):
        return False, "not_object", None
    level = obj.get("risk_level")
    if level not in ("LOW", "MEDIUM", "HIGH", "UNKNOWN"):
        return False, "bad_risk_level", None
    score = obj.get("risk_score")
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not (0 <= float(score) <= 100):
        return False, "bad_risk_score", None
    summary = obj.get("summary_vi")
    if not isinstance(summary, str) or not summary.strip():
        return False, "empty_summary_vi", None
    reasons = obj.get("reasons")
    if not isinstance(reasons, list) or any(not isinstance(r, dict) for r in reasons):
        return False, "bad_reasons", None
    missing = obj.get("missing_data", [])
    if not isinstance(missing, list):
        return False, "bad_missing_data", None
    confidence = obj.get("confidence")
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not (0 <= float(confidence) <= 1):
        return False, "bad_confidence", None
    return True, "", {
        "risk_level": str(level),
        "risk_score": round(float(score), 2),
        "summary_vi": summary.strip(),
        "reasons": reasons,
        "missing_data": [str(x) for x in missing],
        "confidence": round(float(confidence), 3),
    }


def parse_ai_json_content(content: str) -> Any:
    text_content = (content or "").strip()
    if not text_content:
        return None
    if text_content.startswith("```"):
        lines = text_content.splitlines()
        if len(lines) >= 2:
            lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text_content = "\n".join(lines).strip()
    try:
        return json.loads(text_content)
    except ValueError:
        start = text_content.find("{")
        end = text_content.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text_content[start : end + 1])
            except ValueError:
                return None
    return None


def analysis_input_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AnalysisRepository(Protocol):
    async def get_signal_context_data(self, signal_id: int) -> SignalContextData | None: ...

    async def list_signals_missing_context(
        self, *, since_ms: int, limit: int = 20
    ) -> list[SignalContextData]: ...

    async def get_snapshots(self, signal_id: int) -> list[SnapshotRecord]: ...

    async def get_analysis(self, signal_id: int) -> AnalysisRecord | None: ...

    async def save_analysis(self, record: AnalysisRecord) -> None: ...

    async def count_analysis_calls_today(self, day_start_ms: int) -> int: ...

    async def enqueue_analysis_notification(
        self,
        *,
        signal_id: int,
        chat_id: str,
        text: str,
        expires_at: int,
        created_at: int,
    ) -> bool: ...


class SqlAnalysisRepository(SqlExternalRepository):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        super().__init__(session_factory)
        self._session_factory = session_factory

    async def get_signal_context_data(
        self, signal_id: int
    ) -> SignalContextData | None:
        async with self._session_factory() as session:
            row = await session.get(Signal, signal_id)
            if row is None:
                return None
            base_asset = derive_base_asset(row.symbol)
            mapping = await session.get(CoinMapping, base_asset)
            multiplier = (
                float(mapping.contract_multiplier)
                if mapping is not None and mapping.contract_multiplier and mapping.contract_multiplier > 0
                else 1.0
            )
            return _signal_row_to_context(row, contract_multiplier=multiplier)

    async def list_signals_missing_context(
        self, *, since_ms: int, limit: int = 20
    ) -> list[SignalContextData]:
        async with self._session_factory() as session:
            aggregate_exists = (
                select(ExternalSnapshot.id)
                .where(
                    ExternalSnapshot.signal_id == Signal.id,
                    ExternalSnapshot.provider == PROVIDER_AGGREGATE,
                )
                .exists()
            )
            rows = (
                await session.execute(
                    select(Signal)
                    .where(Signal.trigger_time >= since_ms, ~aggregate_exists)
                    .order_by(Signal.trigger_time.desc(), Signal.id.desc())
                    .limit(limit)
                )
            ).scalars().all()
            return [
                _signal_row_to_context(r) for r in rows
            ]

    async def get_snapshots(self, signal_id: int) -> list[SnapshotRecord]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(ExternalSnapshot)
                    .where(ExternalSnapshot.signal_id == signal_id)
                    .order_by(ExternalSnapshot.id.asc())
                )
            ).scalars().all()
            return [
                SnapshotRecord(
                    signal_id=int(r.signal_id),
                    symbol=r.symbol,
                    base_asset=r.base_asset,
                    fetched_at=int(r.fetched_at),
                    provider=r.provider,
                    match_status=r.match_status,
                    summary=r.summary,
                    venues=r.venues,
                    dex_pools=r.dex_pools,
                    risk_metrics=r.risk_metrics,
                    missing_data=r.missing_data,
                    raw=r.raw,
                )
                for r in rows
            ]

    async def get_analysis(self, signal_id: int) -> AnalysisRecord | None:
        async with self._session_factory() as session:
            row = await session.get(SignalAnalysis, signal_id)
            if row is None:
                return None
            return _analysis_row_to_record(row)

    async def save_analysis(self, record: AnalysisRecord) -> None:
        async with self._session_factory() as session:
            row = await session.get(SignalAnalysis, record.signal_id)
            if row is None:
                row = SignalAnalysis(signal_id=record.signal_id)
                session.add(row)
            row.created_at = record.created_at
            row.provider = record.provider
            row.model = record.model
            row.prompt_version = record.prompt_version
            row.input_hash = record.input_hash
            row.risk_level = record.risk_level
            row.risk_score = record.risk_score
            row.summary = record.summary
            row.reasons = record.reasons
            row.missing_data = record.missing_data
            row.raw = record.raw
            row.status = record.status
            row.latency_ms = record.latency_ms
            row.cost_usd = record.cost_usd
            await session.commit()

    async def count_analysis_calls_today(self, day_start_ms: int) -> int:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(func.count())
                .select_from(SignalAnalysis)
                .where(
                    SignalAnalysis.created_at >= day_start_ms,
                    SignalAnalysis.status.in_(("DONE", "FAILED")),
                )
            )
            return int(value or 0)

    async def enqueue_analysis_notification(
        self,
        *,
        signal_id: int,
        chat_id: str,
        text: str,
        expires_at: int,
        created_at: int,
    ) -> bool:
        dedupe_key = f"ANALYSIS:{signal_id}"
        async with self._session_factory() as session:
            exists = await session.scalar(
                select(Notification.id).where(Notification.dedupe_key == dedupe_key)
            )
            if exists is not None:
                return False
            session.add(
                Notification(
                    dedupe_key=dedupe_key,
                    kind="ANALYSIS",
                    signal_id=signal_id,
                    chat_id=chat_id,
                    text=text,
                    status="PENDING",
                    attempts=0,
                    next_attempt_at=None,
                    expires_at=expires_at,
                    created_at=created_at,
                )
            )
            try:
                await session.commit()
                return True
            except IntegrityError:
                await session.rollback()
                return False


def _signal_row_to_context(
    row: Signal, *, contract_multiplier: float = 1.0
) -> SignalContextData:
    return SignalContextData(
        id=int(row.id),
        symbol=row.symbol,
        base_asset=derive_base_asset(row.symbol),
        trigger_time=int(row.trigger_time),
        trigger_price=float(row.trigger_price),
        market_cap_usd=row.market_cap_usd,
        qv24_usd=row.qv24_usd,
        funding_rate=row.funding_rate,
        basis_pct=row.basis_pct,
        score=row.score,
        chg_5m_pct=row.chg_5m_pct,
        taker_buy_5m=row.taker_buy_5m,
        vol_ratio_5m=row.vol_ratio_5m,
        leg_duration_min=row.leg_duration_min,
        contract_multiplier=contract_multiplier,
    )


def _analysis_row_to_record(row: SignalAnalysis) -> AnalysisRecord:
    return AnalysisRecord(
        signal_id=int(row.signal_id),
        created_at=int(row.created_at),
        provider=row.provider,
        model=row.model,
        prompt_version=row.prompt_version,
        input_hash=row.input_hash,
        risk_level=str(row.risk_level) if row.risk_level is not None else None,
        risk_score=row.risk_score,
        summary=row.summary,
        reasons=row.reasons,
        missing_data=row.missing_data,
        raw=row.raw,
        status=str(row.status),
        latency_ms=row.latency_ms,
        cost_usd=row.cost_usd,
    )


def serialize_analysis(record: AnalysisRecord | None) -> dict[str, Any] | None:
    if record is None:
        return None
    return {
        "signal_id": record.signal_id,
        "created_at": record.created_at,
        "provider": record.provider,
        "model": record.model,
        "prompt_version": record.prompt_version,
        "input_hash": record.input_hash,
        "risk_level": record.risk_level,
        "risk_score": record.risk_score,
        "summary": record.summary,
        "reasons": record.reasons or [],
        "missing_data": record.missing_data or [],
        "status": record.status,
        "latency_ms": record.latency_ms,
        "cost_usd": record.cost_usd,
        "raw": record.raw,
    }


def format_analysis_followup_text(
    signal: SignalContextData,
    record: AnalysisRecord,
    *,
    public_base_url: str = "http://localhost:8080",
) -> str:
    level = html.escape(str(record.risk_level or "UNKNOWN"))
    score = "-" if record.risk_score is None else f"{float(record.risk_score):.0f}"
    summary = html.escape(str(record.summary or "Chưa có tóm tắt."))
    sym = html.escape(signal.symbol)
    base = html.escape(public_base_url.rstrip("/"), quote=True)
    lines = [
        f"ℹ️ <b>PHÂN TÍCH THAM KHẢO #{signal.id} — {sym}</b>",
        f"Risk tất định/AI: <b>{level}</b> · score {score}/100 (tham khảo, không phải khuyến nghị vào lệnh)",
        summary[:1200],
    ]
    reasons = record.reasons or []
    if reasons:
        top = []
        for r in reasons[:3]:
            if isinstance(r, Mapping):
                top.append(
                    html.escape(
                        f"{r.get('metric', '-')}={r.get('value', '-')}: {r.get('interpretation', '')}"
                    )
                )
        if top:
            lines.append("Lý do: " + " · ".join(top))
    if record.missing_data:
        lines.append("Thiếu dữ liệu: " + html.escape(", ".join(record.missing_data[:6])))
    lines.append(f'Web: <a href="{base}/signals">{base}/signals</a>')
    text = "\n".join(lines)
    return text[:4096]


class SignalContextService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: Any,
        external_service: Any,
        *,
        ai_client: OpenCodeClient | Any | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._external = external_service
        self._ai = ai_client or OpenCodeClient(settings_provider)
        self._clock = clock or now_ms
        self._last_refresh_ms: dict[int, int] = {}
        self._ai_auth_blocked = False
        self._ai_cooldown_until_ms = 0
        self.ai_failed_total = 0
        self.ai_calls_total = 0

    async def process_signal(
        self,
        signal_id: int,
        *,
        force_context: bool = False,
        force_ai: bool = False,
    ) -> dict[str, Any] | None:
        data = await self._repo.get_signal_context_data(signal_id)
        if data is None:
            return None
        settings = self._settings_provider()
        now = self._clock()
        results: dict[str, Any] = {}
        if settings.enable_signal_context:
            try:
                results = await self._external.collect_for_signal(
                    signal_id=signal_id,
                    symbol=data.symbol,
                    base_asset=data.base_asset,
                    force=force_context,
                )
            except Exception:
                logger.exception(
                    "External collect error", extra={"job": "signal_context", "context": {"signal_id": signal_id}}
                )
                results = {}
        # Lấy tất cả snapshot provider của signal (kể cả cache vừa lưu)
        snapshots = await self._repo.get_snapshots(signal_id)
        provider_results: dict[str, Any] = {}
        for snap in snapshots:
            if snap.provider == PROVIDER_AGGREGATE:
                continue
            provider_results[snap.provider] = _SnapshotAsProviderResult(snap)
        if results and not provider_results:
            provider_results = dict(results)
        aggregate_missing: list[str] = []
        for snap in snapshots:
            if snap.provider != PROVIDER_AGGREGATE and snap.missing_data:
                aggregate_missing.extend(snap.missing_data)
        for pr in provider_results.values():
            aggregate_missing.extend(getattr(pr, "missing_data", None) or [])
        aggregate_missing = list(dict.fromkeys(aggregate_missing))
        multiplier = float(data.contract_multiplier or 1.0)
        token_price = data.trigger_price / multiplier if multiplier > 0 else data.trigger_price
        risk_metrics = compute_risk_metrics(
            binance_volume_24h_usd=data.qv24_usd,
            market_cap_usd=data.market_cap_usd,
            signal_price=token_price,
            provider_results=provider_results,
            missing_data=aggregate_missing,
        )
        det_level, det_score, det_reasons = deterministic_risk(
            risk_metrics, missing_data=aggregate_missing
        )
        risk_metrics["deterministic_risk_level"] = det_level
        risk_metrics["deterministic_risk_score"] = det_score
        risk_metrics["deterministic_reasons"] = det_reasons
        sources_ok = int((risk_metrics.get("data_quality") or {}).get("sources_ok") or 0)
        await self._repo.save_snapshot(
            SnapshotRecord(
                signal_id=signal_id,
                symbol=data.symbol,
                base_asset=data.base_asset,
                fetched_at=now,
                provider=PROVIDER_AGGREGATE,
                match_status="matched" if sources_ok > 0 else "unmatched",
                summary={
                    "deterministic_risk_level": det_level,
                    "deterministic_risk_score": det_score,
                    "providers": sorted(provider_results.keys()),
                },
                risk_metrics=risk_metrics,
                missing_data=aggregate_missing,
            )
        )
        input_payload = {
            "signal": {
                "id": data.id,
                "symbol": data.symbol,
                "base_asset": data.base_asset,
                "trigger_time": data.trigger_time,
                "trigger_price": data.trigger_price,
                "contract_multiplier": multiplier,
                "token_price_usd": token_price,
                "market_cap_usd": data.market_cap_usd,
                "qv24_usd": data.qv24_usd,
                "funding_rate": data.funding_rate,
                "basis_pct": data.basis_pct,
                "score": data.score,
                "chg_5m_pct": data.chg_5m_pct,
                "taker_buy_5m": data.taker_buy_5m,
                "vol_ratio_5m": data.vol_ratio_5m,
                "leg_duration_min": data.leg_duration_min,
            },
            "risk_metrics": {
                k: v for k, v in risk_metrics.items() if k != "venues"
            },
            "venues": risk_metrics.get("venues", []),
            "missing_data": aggregate_missing,
        }
        input_hash = analysis_input_hash(input_payload)
        record = AnalysisRecord(
            signal_id=signal_id,
            created_at=now,
            provider="rule_based",
            model=None,
            prompt_version=settings.ai_prompt_version,
            input_hash=input_hash,
            risk_level=det_level,
            risk_score=det_score,
            summary=(
                f"Risk tất định {det_level} ({det_score}/100) từ {sources_ok} nguồn ngoài; "
                f"Binance share {float(risk_metrics.get('binance_share_pct') or 0):.1f}%."
            ),
            reasons=det_reasons,
            missing_data=aggregate_missing,
            raw={"deterministic": True},
            status="SKIPPED",
            latency_ms=0,
            cost_usd=0.0,
        )
        if settings.enable_ai_analysis:
            if self._ai_auth_blocked:
                record.status = "FAILED"
                record.raw = {
                    "deterministic": True,
                    "ai_error": "auth_temporarily_disabled",
                    "kind": "auth",
                }
                self.ai_failed_total += 1
            elif now < self._ai_cooldown_until_ms:
                record.status = "FAILED"
                record.raw = {
                    "deterministic": True,
                    "ai_error": "cooldown",
                    "kind": "rate_limit",
                    "cooldown_until_ms": self._ai_cooldown_until_ms,
                }
                self.ai_failed_total += 1
            else:
                day_start = (now // DAY_MS) * DAY_MS
                calls_today = await self._repo.count_analysis_calls_today(day_start)
                if calls_today >= settings.ai_max_calls_per_day:
                    record.status = "FAILED"
                    record.raw = {
                        "deterministic": True,
                        "ai_error": "daily_cap",
                        "calls_today": calls_today,
                    }
                    self.ai_failed_total += 1
                else:
                    messages = [
                        {"role": "system", "content": SYSTEM_BRIEF_PROMPT},
                        {
                            "role": "user",
                            "content": json.dumps(input_payload, ensure_ascii=False),
                        },
                    ]
                    started = time.perf_counter()
                    try:
                        self.ai_calls_total += 1
                        res = await self._ai.complete(
                            messages,
                            session_id=f"{ANALYSIS_SESSION_PREFIX}{signal_id}",
                            model=settings.ai_model,
                            max_tokens=ANALYSIS_MAX_TOKENS,
                        )
                        latency_ms = int((time.perf_counter() - started) * 1000)
                        content = res.get("content", "")
                        parsed = parse_ai_json_content(content)
                        ok, err, validated = validate_ai_brief(parsed)
                        if not ok or validated is None:
                            record.status = "FAILED"
                            record.raw = {
                                "deterministic": True,
                                "ai_error": f"invalid_schema:{err}",
                                "ai_content": (content or "")[:1000],
                                "usage": res.get("usage") or {},
                            }
                            self.ai_failed_total += 1
                        else:
                            record.provider = settings.ai_provider
                            record.model = res.get("model") or settings.ai_model
                            record.prompt_version = settings.ai_prompt_version
                            record.risk_level = validated["risk_level"]
                            record.risk_score = validated["risk_score"]
                            record.summary = validated["summary_vi"]
                            record.reasons = validated["reasons"]
                            record.missing_data = validated["missing_data"]
                            usage = res.get("usage") or {}
                            cost = usage.get("cost_usd")
                            record.status = "DONE"
                            record.latency_ms = latency_ms
                            record.cost_usd = float(cost) if isinstance(cost, (int, float)) else 0.0
                            record.raw = {
                                "deterministic_risk_level": det_level,
                                "deterministic_risk_score": det_score,
                                "confidence": validated["confidence"],
                                "usage": usage,
                            }
                    except AiProviderError as exc:
                        record.status = "FAILED"
                        record.raw = {
                            "deterministic": True,
                            "ai_error": str(exc),
                            "kind": exc.kind,
                            "status_code": exc.status_code,
                        }
                        self.ai_failed_total += 1
                        if exc.kind == "auth":
                            self._ai_auth_blocked = True
                            logger.warning(
                                "OpenCode Go auth failed; tạm tắt AI tới khi sửa key",
                                extra={"job": "analysis", "context": {"signal_id": signal_id, "status_code": exc.status_code}},
                            )
                        elif exc.kind == "rate_limit":
                            wait_s = exc.retry_after_s or 60
                            self._ai_cooldown_until_ms = now + max(1, int(wait_s)) * 1000
                            logger.warning(
                                "OpenCode Go rate limit; cooldown",
                                extra={"job": "analysis", "context": {"signal_id": signal_id, "wait_s": wait_s}},
                            )
                    except Exception as exc:
                        record.status = "FAILED"
                        record.raw = {
                            "deterministic": True,
                            "ai_error": f"{type(exc).__name__}",
                        }
                        self.ai_failed_total += 1
        await self._repo.save_analysis(record)
        status = record.status
        if (
            settings.tg_notify_analysis
            and settings.telegram_chat_id.strip()
            and status == "DONE"
        ):
            try:
                text = format_analysis_followup_text(
                    data, record, public_base_url=settings.public_base_url
                )
                await self._repo.enqueue_analysis_notification(
                    signal_id=signal_id,
                    chat_id=settings.telegram_chat_id.strip(),
                    text=text,
                    expires_at=now + ANALYSIS_TTL_MS,
                    created_at=now,
                )
            except Exception:
                logger.exception(
                    "Enqueue analysis follow-up error",
                    extra={"job": "analysis", "context": {"signal_id": signal_id}},
                )
        return {
            "signal_id": signal_id,
            "status": status,
            "deterministic_risk_level": det_level,
            "deterministic_risk_score": det_score,
            "risk_metrics": risk_metrics,
            "analysis": serialize_analysis(record),
        }

    async def build_context_view(self, signal_id: int) -> dict[str, Any]:
        snapshots = await self._repo.get_snapshots(signal_id)
        analysis = await self._repo.get_analysis(signal_id)
        providers = []
        aggregate = None
        for snap in snapshots:
            if snap.provider == PROVIDER_AGGREGATE:
                aggregate = snap
                continue
            summary = snap.summary or {}
            providers.append(
                {
                    "provider": snap.provider,
                    "match_status": snap.match_status,
                    "fetched_at": snap.fetched_at,
                    "stale": bool(summary.get("stale")),
                    "cached": bool(summary.get("cached")),
                    "summary": summary,
                    "venues": snap.venues or [],
                    "dex_pools": snap.dex_pools or [],
                    "missing_data": snap.missing_data or [],
                    "source": snap.provider,
                }
            )
        deterministic = None
        if aggregate is not None:
            rm = aggregate.risk_metrics or {}
            deterministic = {
                "risk_level": rm.get("deterministic_risk_level"),
                "risk_score": rm.get("deterministic_risk_score"),
                "reasons": rm.get("deterministic_reasons") or [],
            }
        missing_data = (
            list(aggregate.missing_data or [])
            if aggregate is not None
            else ["no_context_yet"]
        )
        return {
            "signal_id": signal_id,
            "status": "ready" if providers else "missing",
            "providers": providers,
            "risk_metrics": (
                {k: v for k, v in (aggregate.risk_metrics or {}).items()}
                if aggregate is not None
                else None
            ),
            "deterministic_risk": deterministic,
            "analysis": serialize_analysis(analysis),
            "missing_data": missing_data,
            "note": (
                "Chưa đủ dữ liệu đa sàn (job signal_context chưa chạy hoặc provider lỗi)."
                if not providers
                else ""
            ),
        }

    def can_refresh(self, signal_id: int, now: int) -> bool:
        last = self._last_refresh_ms.get(signal_id)
        return last is None or now - last >= REFRESH_MIN_INTERVAL_MS

    async def refresh_signal(self, signal_id: int) -> dict[str, Any]:
        now = self._clock()
        if not self.can_refresh(signal_id, now):
            return {"rate_limited": True, "signal_id": signal_id}
        self._last_refresh_ms[signal_id] = now
        processed = await self.process_signal(
            signal_id, force_context=True, force_ai=True
        )
        if processed is None:
            return {"not_found": True, "signal_id": signal_id}
        return await self.build_context_view(signal_id)


@dataclass(slots=True)
class _SnapshotAsProviderResult:
    snap: SnapshotRecord

    @property
    def provider(self) -> str:
        return self.snap.provider

    @property
    def match_status(self) -> str:
        return self.snap.match_status

    @property
    def fetched_at(self) -> int:
        return self.snap.fetched_at

    @property
    def summary(self) -> dict[str, Any]:
        return self.snap.summary or {}

    @property
    def venues(self) -> list[dict[str, Any]] | None:
        return self.snap.venues

    @property
    def dex_pools(self) -> list[dict[str, Any]] | None:
        return self.snap.dex_pools

    @property
    def missing_data(self) -> list[str]:
        return self.snap.missing_data or []

    @property
    def raw(self) -> dict[str, Any] | None:
        return self.snap.raw


class SignalContextWorker:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        service: SignalContextService,
        repository: AnalysisRepository,
        *,
        housekeeping_repo: Any | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._service = service
        self._repo = repository
        self._hk = housekeeping_repo
        self._clock = clock or now_ms

    async def run_once(self, *, now_ms_value: int | None = None) -> dict[str, Any]:
        settings = self._settings_provider()
        now = now_ms_value if now_ms_value is not None else self._clock()
        if not settings.enable_signal_context:
            return {"processed": 0, "skipped": True}
        signals = await self._repo.list_signals_missing_context(
            since_ms=now - CONTEXT_WINDOW_MS, limit=20
        )
        processed = 0
        failed = 0
        for sig in signals:
            try:
                await self._service.process_signal(sig.id)
                processed += 1
            except Exception:
                failed += 1
                logger.exception(
                    "Signal context process error",
                    extra={"job": "signal_context", "context": {"signal_id": sig.id}},
                )
        if self._hk is not None:
            try:
                await self._hk.record_job(
                    "signal_context",
                    ok=(failed == 0),
                    error=(f"{failed} signal lỗi" if failed else None),
                    meta={
                        "processed": processed,
                        "failed": failed,
                        "pending_found": len(signals),
                    },
                    now_ms_value=now,
                )
            except Exception:
                logger.exception("Record signal_context job error", extra={"job": "signal_context"})
        return {"processed": processed, "failed": failed, "pending_found": len(signals)}

    async def run(self, stop_event: "asyncio.Event") -> None:
        import asyncio

        while not stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Signal context worker error", extra={"job": "signal_context"})
                if self._hk is not None:
                    try:
                        await self._hk.record_job(
                            "signal_context",
                            ok=False,
                            error="worker_error",
                            now_ms_value=self._clock(),
                        )
                    except Exception:
                        pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass
