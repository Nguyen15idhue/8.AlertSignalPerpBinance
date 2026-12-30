"""AI Chat tổng quát (P6-11→P6-16): free-form, read-only, không gán rule nội dung.

- Chỉ system prompt mô tả vai trò + tool dữ liệu (không schema/rule/template câu trả lời).
- Tool read-only: SQL SELECT/SHOW/EXPLAIN (transaction read-only, timeout/limit, chặn secret),
  helper lịch sử coin/paper/live, web_search/web_fetch (cào trang công khai có chặn private host),
  market API (CoinPaprika/DexScreener), nến Binance lịch sử qua Gateway bucket adhoc.
- OpenCode Go streaming SSE + multi-step tool loop; lưu session/message/tool_call; lỗi fail-open.
- Không ghi signals/paper/outcomes/settings, không đặt lệnh, không lộ secret.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import json
import logging
import re
import socket
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from sqlalchemy import asc, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import ROOT_DIR, Settings
from app.models import (
    AiChatMessage,
    AiChatSession,
    AiChatToolCall,
    Base,
    Kline1m,
    PaperTrade,
    Signal,
    SignalAnalysis,
    Symbol,
)
from app.services.ai_client import (
    CHAT_SESSION_PREFIX,
    AiProviderError,
    OpenCodeClient,
)
from app.services.external_data import (
    AssetContext,
    CoinPaprikaAdapter,
    DexScreenerAdapter,
    map_dexscreener_asset,
)
from app.services.queries import get_klines, get_signal_detail, list_paper_trades, list_signals
from app.services.stats import get_paper_summary

logger = logging.getLogger(__name__)

DAY_MS = 86_400_000
MAX_SQL_ROWS = 500
MAX_SQL_LEN = 5000
MAX_FETCH_CHARS = 20_000
MAX_FETCH_BYTES = 2_000_000
WEB_USER_AGENT = "Mozilla/5.0 (compatible; pump-short-radar/1.0; +https://localhost)"
FORBIDDEN_SQL_KEYWORDS = (
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "truncate",
    "replace",
    "grant",
    "revoke",
    "rename",
    "call",
    "execute",
    "prepare",
    "lock",
    "unlock",
    "set",
    "into",
    "outfile",
    "dumpfile",
    "load_file",
    "sleep",
    "benchmark",
    "commit",
    "rollback",
    "savepoint",
    "grants",
    "variables",
    "processlist",
    "slave",
    "master",
    "plugins",
)
FORBIDDEN_SCHEMAS = ("mysql.", "performance_schema", "sys.")
DEFAULT_CHAT_PROMPT = (
    "Bạn là trợ lý phân tích dữ liệu của Pump-Short Radar (paper-only, Binance USDⓈ-M). "
    "Bạn được đọc mọi dữ liệu nghiệp vụ qua tool read-only và tra cứu ngoài khi cần. "
    "Trả lời đúng trọng tâm, ngắn gọn, ít lan man, nêu nguồn/thời điểm dữ liệu, nói rõ khi thiếu dữ liệu/không chắc. "
    "Không ghi/sửa dữ liệu lõi, không đặt lệnh thật, không lộ secret."
)


def now_ms() -> int:
    return int(time.time() * 1000)


def validate_readonly_sql(sql: str) -> str:
    """Guard thuần: chỉ SELECT/SHOW/EXPLAIN đơn câu, không từ khóa ghi, không schema hệ thống."""
    if not isinstance(sql, str):
        raise ValueError("SQL phải là chuỗi")
    cleaned = sql.strip()
    if not cleaned:
        raise ValueError("SQL rỗng")
    if len(cleaned) > MAX_SQL_LEN:
        raise ValueError(f"SQL quá dài (> {MAX_SQL_LEN} ký tự)")
    if ";" in cleaned.rstrip(";"):
        raise ValueError("Chỉ cho phép 1 câu lệnh SELECT/SHOW/EXPLAIN")
    cleaned = cleaned.rstrip(";").strip()
    lowered = cleaned.lower()
    if "--" in lowered or "/*" in lowered or "*/" in lowered or "#" in lowered:
        raise ValueError("Không cho phép comment trong SQL")
    if not re.match(r"^(select|show|explain)\b", lowered):
        raise ValueError("Chỉ cho phép SELECT/SHOW/EXPLAIN (read-only)")
    if lowered.startswith("show") and not re.match(
        r"^show\s+(?:full\s+)?(?:tables|columns|index|indexes|warnings|errors)(?:\s|$)",
        lowered,
    ):
        raise ValueError("SHOW chỉ cho phép tables/columns/indexes/warnings/errors")
    for schema in FORBIDDEN_SCHEMAS:
        if schema in lowered:
            raise ValueError("Không cho phép đọc schema hệ thống")
    for kw in FORBIDDEN_SQL_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", lowered):
            raise ValueError(f"Từ khóa không được phép trong SQL read-only: {kw}")
    return cleaned


def db_schema_summary() -> str:
    """Tóm tắt tên bảng + cột thật từ ORM để AI viết SQL đúng ngay, không đoán cột."""
    lines: list[str] = []
    for name in sorted(Base.metadata.tables):
        table = Base.metadata.tables[name]
        cols = [c.name for c in table.columns]
        lines.append(f"- {name}: {', '.join(cols)}")
    return "\n".join(lines)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, (bytes, bytearray)):
        try:
            return value.decode("utf-8", errors="replace")
        except Exception:
            return str(value)
    return str(value)


# ---------------------------------------------------------------------------
# Tool definitions (OpenAI function calling)
# ---------------------------------------------------------------------------
def build_chat_tool_schemas(*, web_enabled: bool = True) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "db_query",
                "description": (
                    "Chạy một câu SQL SELECT/SHOW/EXPLAIN read-only trên DB nghiệp vụ "
                    "(mọi bảng signals, paper_trades, outcomes trong signals, klines_1m, symbols, "
                    "coin_mapping, token_info_cache, notifications, app_settings, job_runs, api_state, "
                    "funding_quotes, external_*, ai_chat_*; tối đa 500 dòng, timeout 5s). "
                    "Không cho phép ghi/xóa/DDL/secret."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"sql": {"type": "string"}},
                    "required": ["sql"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_db_schema",
                "description": (
                    "Lấy danh sách bảng và tên cột chính xác của DB nghiệp vụ (nên gọi trước khi viết SQL lạ). "
                    "Có thể truyền table để xem chi tiết 1 bảng."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"table": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_coin_history",
                "description": (
                    "Lịch sử của một coin trong DB: các signal pump (kèm outcome/label/peak/drawdown/returns), "
                    "paper trades A/B, thống kê nến 1m đã lưu. Dùng khi hỏi coin đã pump/dump lần nào."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string", "description": "vd INITUSDT"},
                        "days": {"type": "integer", "minimum": 1, "maximum": 365},
                    },
                    "required": ["symbol"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_paper_summary",
                "description": (
                    "KPI paper/outcome trong N ngày gần đây: số signal, tỷ lệ nhãn (DONE, loại INCOMPLETE), "
                    "win rate/expectancy/PF/PnL A/B, fill rate B, độ nhạy slippage, skipped."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer", "minimum": 1, "maximum": 365}
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_live_market",
                "description": "Giá mark/index, funding, basis, mcap, qv24, thay đổi 24h hiện tại của một symbol từ RAM live store + DB.",
                "parameters": {
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "fetch_binance_klines",
                "description": (
                    "Lấy nến Binance Futures public qua Gateway (bucket adhoc, tôn trọng api_state/blocked_until) "
                    "cho lịch sử ngoài retention DB. interval 1m/5m/15m/1h/4h/1d; limit 1..500."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "interval": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                    },
                    "required": ["symbol"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "fetch_external_market",
                "description": (
                    "Lấy dữ liệu thị trường công khai của coin từ provider ngoài: coinpaprika (cơ cấu volume theo sàn) "
                    "hoặc dexscreener (DEX pools cần chain_id + contract_address). Trả về sàn/pool/giá/volume kèm nguồn thời điểm."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "provider": {"type": "string", "enum": ["coinpaprika", "dexscreener"]},
                        "base_asset": {"type": "string"},
                        "normalized_base": {"type": "string"},
                        "chain_id": {"type": "string"},
                        "contract_address": {"type": "string"},
                    },
                    "required": ["provider", "base_asset"],
                },
            },
        },
    ]
    if web_enabled:
        tools.extend(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "web_search",
                        "description": "Tìm kiếm web công khai (DuckDuckGo HTML) theo truy vấn người dùng hỏi.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "query": {"type": "string"},
                                "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                            },
                            "required": ["query"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "web_fetch",
                        "description": (
                            "Tải/cào nội dung trang công khai (HTML/text/JSON) theo URL http(s), chặn host nội bộ/private IP, "
                            "có timeout/giới hạn kích thước, trả text đã rút gọn kèm URL/thời điểm."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "url": {"type": "string"},
                                "max_chars": {"type": "integer", "minimum": 500, "maximum": 20000},
                            },
                            "required": ["url"],
                        },
                    },
                },
            ]
        )
    return tools


# ---------------------------------------------------------------------------
# Web helpers
# ---------------------------------------------------------------------------
from html.parser import HTMLParser


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip == 0 and data.strip():
            self.parts.append(data.strip())


def html_to_text(raw_html: str) -> str:
    parser = _HtmlTextExtractor()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        pass
    text_out = " ".join(parser.parts)
    return re.sub(r"\s+", " ", text_out).strip()


def parse_web_search_html(html_text: str, *, limit: int = 5) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    # DuckDuckGo HTML: <a rel="nofollow" class="result__a" href="...">title</a> + class result__snippet
    anchors = re.findall(
        r'<a[^>]+class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    snippets = re.findall(
        r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|td)>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for idx, (href, title_html) in enumerate(anchors[: max(1, min(10, limit))]):
        url = html.unescape(href)
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith(("http://", "https://")):
            continue
        title = html_to_text(html.unescape(title_html))
        snippet = ""
        if idx < len(snippets):
            snippet = html_to_text(html.unescape(snippets[idx]))
        results.append({"title": title, "url": url, "snippet": snippet})
    return results


def _host_is_public(hostname: str, resolver: Callable[[str], list[str]]) -> tuple[bool, str]:
    if not hostname:
        return False, "empty_host"
    low = hostname.lower().rstrip(".")
    if low in ("localhost", "localhost.localdomain") or low.endswith(".local"):
        return False, "private_host_blocked"
    if low.endswith(".internal"):
        return False, "private_host_blocked"
    try:
        literal_ip = ipaddress.ip_address(low.strip("[]"))
        candidates = [str(literal_ip)]
    except ValueError:
        try:
            infos = resolver(hostname)
            candidates = []
            for info in infos:
                if isinstance(info, (tuple, list)) and len(info) >= 5:
                    candidates.append(str(info[4]))
                elif isinstance(info, str):
                    candidates.append(info)
            candidates = [c for c in candidates if c]
        except Exception:
            return False, "dns_resolve_failed"
    if not candidates:
        return False, "dns_resolve_failed"
    for cand in candidates:
        try:
            ip = ipaddress.ip_address(cand.split("%")[0])
        except ValueError:
            return False, "bad_resolved_ip"
        mapped = getattr(ip, "ipv4_mapped", None)
        sixtofour = getattr(ip, "sixtofour", None)
        candidates_ips = [ip]
        if mapped is not None:
            candidates_ips.append(mapped)
        if sixtofour is not None:
            candidates_ips.append(sixtofour)
        for check_ip in candidates_ips:
            if (
                check_ip.is_private
                or check_ip.is_loopback
                or check_ip.is_link_local
                or check_ip.is_multicast
                or check_ip.is_reserved
                or check_ip.is_unspecified
            ):
                return False, "private_host_blocked"
    return True, ""


def _default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None)
    return [str(i[4][0]) for i in infos]


# ---------------------------------------------------------------------------
# Tool executor
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class ToolOutcome:
    ok: bool
    result: Any = None
    error: str | None = None
    citations: list[dict[str, Any]] | None = None
    summary: str = ""


class ChatToolbox:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        session_factory: async_sessionmaker[AsyncSession] | None,
        *,
        live_store: Any | None = None,
        rest_client: Any | None = None,
        external_adapters: Mapping[str, Any] | None = None,
        web_transport: httpx.AsyncBaseTransport | None = None,
        host_resolver: Callable[[str], list[str]] | None = None,
        clock: Callable[[], int] | None = None,
        search_url: str = "https://html.duckduckgo.com/html/",
    ) -> None:
        self._settings_provider = settings_provider
        self._session_factory = session_factory
        self._live_store = live_store
        self._rest_client = rest_client
        self._external_adapters = dict(external_adapters or {})
        self._web_transport = web_transport
        self._host_resolver = host_resolver or _default_resolver
        self._clock = clock or now_ms
        self._search_url = search_url
        self.tool_errors_total = 0

    async def execute(self, name: str, args: Mapping[str, Any] | None) -> ToolOutcome:
        args = dict(args or {})
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            self.tool_errors_total += 1
            return ToolOutcome(ok=False, error=f"unknown_tool:{name}")
        try:
            out = await handler(args)
            return out
        except Exception as exc:
            self.tool_errors_total += 1
            logger.warning(
                "AI chat tool error",
                extra={
                    "job": "ai_chat",
                    "context": {"tool": name, "error": type(exc).__name__},
                },
            )
            return ToolOutcome(ok=False, error=f"{type(exc).__name__}: {str(exc)[:200]}")

    async def _tool_db_query(self, args: dict[str, Any]) -> ToolOutcome:
        try:
            sql = validate_readonly_sql(str(args.get("sql") or ""))
        except ValueError as exc:
            self.tool_errors_total += 1
            return ToolOutcome(ok=False, error=str(exc))
        if self._session_factory is None:
            return ToolOutcome(ok=False, error="database_unavailable")
        now = self._clock()
        async with self._session_factory() as session:
            try:
                # Lớp bảo vệ thứ hai: transaction read-only + timeout server 5s; rollback sau khi đọc.
                await session.execute(text("SET SESSION max_execution_time = 5000"))
                await session.execute(text("START TRANSACTION READ ONLY"))
                res = await session.execute(text(sql))
                mapping = res.mappings()
                rows_raw = mapping.fetchmany(MAX_SQL_ROWS + 1)
                truncated = len(rows_raw) > MAX_SQL_ROWS
                rows_raw = rows_raw[:MAX_SQL_ROWS]
                columns = list(rows_raw[0].keys()) if rows_raw else list(mapping.keys())
                try:
                    await session.execute(text("SET SESSION max_execution_time = 0"))
                except Exception:
                    pass
                await session.rollback()
            except Exception as exc:
                await session.rollback()
                try:
                    await session.execute(text("SET SESSION max_execution_time = 0"))
                    await session.rollback()
                except Exception:
                    pass
                self.tool_errors_total += 1
                return ToolOutcome(ok=False, error=f"sql_error:{type(exc).__name__}:{str(exc)[:160]}")
        rows = [[_json_safe(r.get(c)) for c in columns] for r in rows_raw]
        return ToolOutcome(
            ok=True,
            result={"columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated},
            citations=[{"source": "db", "detail": sql[:120].replace("\n", " "), "fetched_at": now}],
            summary=f"SELECT {len(rows)} rows",
        )

    async def _tool_get_db_schema(self, args: dict[str, Any]) -> ToolOutcome:
        now = self._clock()
        filter_table = str(args.get("table") or "").strip()
        tables_out: list[dict[str, Any]] = []
        for name in sorted(Base.metadata.tables):
            if filter_table and name != filter_table:
                continue
            table = Base.metadata.tables[name]
            tables_out.append(
                {
                    "table": name,
                    "columns": [c.name for c in table.columns],
                    "primary_key": [c.name for c in table.primary_key.columns],
                }
            )
        if filter_table and not tables_out:
            return ToolOutcome(
                ok=False,
                error=f"unknown_table:{filter_table}; dùng get_db_schema không tham số để xem danh sách",
            )
        return ToolOutcome(
            ok=True,
            result={"tables": tables_out},
            citations=[{"source": "db:metadata", "detail": filter_table or "all tables", "fetched_at": now}],
            summary=f"{len(tables_out)} bảng",
        )

    async def _tool_get_coin_history(self, args: dict[str, Any]) -> ToolOutcome:
        symbol = str(args.get("symbol") or "").strip().upper()
        if not symbol:
            return ToolOutcome(ok=False, error="missing_symbol")
        days = max(1, min(365, int(args.get("days") or 30)))
        if self._session_factory is None:
            return ToolOutcome(ok=False, error="database_unavailable")
        now = self._clock()
        since = now - days * DAY_MS
        async with self._session_factory() as session:
            sig_rows = (
                await session.execute(
                    select(Signal)
                    .where(Signal.symbol == symbol, Signal.trigger_time >= since)
                    .order_by(Signal.trigger_time.asc())
                    .limit(300)
                )
            ).scalars().all()
            kl = (
                await session.execute(
                    select(
                        func.count(Kline1m.symbol),
                        func.min(Kline1m.open_time),
                        func.max(Kline1m.open_time),
                        func.max(Kline1m.high),
                        func.min(Kline1m.low),
                    ).where(Kline1m.symbol == symbol, Kline1m.open_time >= since)
                )
            ).one()
            trades = (
                await session.execute(
                    select(PaperTrade)
                    .where(PaperTrade.symbol == symbol, PaperTrade.opened_at >= since)
                    .order_by(asc(PaperTrade.id))
                    .limit(300)
                )
            ).scalars().all()
        signals = [
            {
                "id": int(r.id),
                "trigger_time": int(r.trigger_time),
                "trigger_price": r.trigger_price,
                "chg_5m_pct": r.chg_5m_pct,
                "vol_ratio_5m": r.vol_ratio_5m,
                "taker_buy_5m": r.taker_buy_5m,
                "score": r.score,
                "leg_duration_min": r.leg_duration_min,
                "outcome_status": str(r.outcome_status),
                "label": str(r.label) if r.label is not None else None,
                "peak_pct": r.peak_pct,
                "max_dd_from_peak_pct": r.max_dd_from_peak_pct,
                "trough_vs_trigger_pct": r.trough_vs_trigger_pct,
                "ret_5m_pct": r.ret_5m_pct,
                "ret_15m_pct": r.ret_15m_pct,
                "ret_30m_pct": r.ret_30m_pct,
                "ret_60m_pct": r.ret_60m_pct,
                "ret_120m_pct": r.ret_120m_pct,
                "alert_status": str(r.alert_status),
            }
            for r in sig_rows
        ]
        paper = [
            {
                "id": int(t.id),
                "signal_id": int(t.signal_id),
                "strategy": str(t.strategy),
                "status": str(t.status),
                "opened_at": t.opened_at,
                "closed_at": t.closed_at,
                "entry_ref_price": t.entry_ref_price,
                "entry_price": t.entry_price,
                "exit_ref_price": t.exit_ref_price,
                "exit_price": t.exit_price,
                "exit_reason": str(t.exit_reason) if t.exit_reason is not None else None,
                "pnl_pct_net": t.pnl_pct_net,
                "pnl_usd": t.pnl_usd,
                "mfe_pct": t.mfe_pct,
                "mae_pct": t.mae_pct,
            }
            for t in trades
        ]
        result = {
            "symbol": symbol,
            "days": days,
            "since_ms": since,
            "signal_count": len(signals),
            "signals": signals,
            "paper_trades": paper,
            "klines_1m": {
                "count": int(kl[0] or 0),
                "first_open_time": kl[1],
                "last_open_time": kl[2],
                "high": kl[3],
                "low": kl[4],
            },
        }
        return ToolOutcome(
            ok=True,
            result=result,
            citations=[
                {"source": "db:signals", "detail": symbol, "fetched_at": now},
                {"source": "db:paper_trades", "detail": symbol, "fetched_at": now},
                {"source": "db:klines_1m", "detail": symbol, "fetched_at": now},
            ],
            summary=f"{len(signals)} signals, {len(paper)} paper trades, {int(kl[0] or 0)} klines",
        )

    async def _tool_get_paper_summary(self, args: dict[str, Any]) -> ToolOutcome:
        days = max(1, min(365, int(args.get("days") or 30)))
        if self._session_factory is None:
            return ToolOutcome(ok=False, error="database_unavailable")
        now = self._clock()
        summary = await get_paper_summary(
            self._session_factory,
            self._settings_provider(),
            from_ms=now - days * DAY_MS,
            to_ms=now,
        )
        return ToolOutcome(
            ok=True,
            result={"days": days, "from_ms": now - days * DAY_MS, "to_ms": now, **summary},
            citations=[{"source": "db:stats", "detail": f"{days} ngày gần nhất", "fetched_at": now}],
            summary=f"{summary.get('total_signals', 0)} signals",
        )

    async def _tool_get_live_market(self, args: dict[str, Any]) -> ToolOutcome:
        symbol = str(args.get("symbol") or "").strip().upper()
        if not symbol:
            return ToolOutcome(ok=False, error="missing_symbol")
        now = self._clock()
        live = None
        if self._live_store is not None:
            live = self._live_store.get(symbol)
        row = None
        if self._session_factory is not None:
            async with self._session_factory() as session:
                row = await session.scalar(select(Symbol).where(Symbol.symbol == symbol))
        if live is None and row is None:
            return ToolOutcome(ok=False, error="symbol_not_found")
        result = {
            "symbol": symbol,
            "mark": live.mark if live is not None else None,
            "index": live.index if live is not None else None,
            "funding_rate": live.funding_rate if live is not None else None,
            "basis_pct": live.basis_pct if live is not None else None,
            "next_funding_time_ms": live.next_funding_time_ms if live is not None else None,
            "live_ts_ms": live.ts_ms if live is not None else None,
            "last_price": row.last_price if row is not None else None,
            "market_cap_usd": row.market_cap_usd if row is not None else None,
            "mcap_source": row.mcap_source if row is not None else None,
            "mcap_price_source": row.mcap_price_source if row is not None else None,
            "qv24_usd": row.qv24_usd if row is not None else None,
            "price_change_24h_pct": row.price_change_24h_pct if row is not None else None,
            "in_universe": bool(row.in_universe) if row is not None else False,
            "universe_reason": row.universe_reason if row is not None else None,
            "fetched_at": now,
        }
        return ToolOutcome(
            ok=True,
            result=result,
            citations=[{"source": "ram:live_store+db:symbols", "detail": symbol, "fetched_at": now}],
            summary=f"{symbol} live market",
        )

    async def _tool_fetch_binance_klines(self, args: dict[str, Any]) -> ToolOutcome:
        symbol = str(args.get("symbol") or "").strip().upper()
        if not symbol:
            return ToolOutcome(ok=False, error="missing_symbol")
        interval = str(args.get("interval") or "1m").strip()
        if interval not in ("1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d"):
            return ToolOutcome(ok=False, error="bad_interval")
        limit = max(1, min(500, int(args.get("limit") or 200)))
        if self._rest_client is None:
            return ToolOutcome(ok=False, error="binance_gateway_unavailable")
        now = self._clock()
        try:
            raw = await self._rest_client.get_klines(
                symbol,
                interval=interval,
                limit=limit,
                priority="ADHOC",
                bucket="adhoc",
                timeout=10.0,
            )
        except Exception as exc:
            self.tool_errors_total += 1
            return ToolOutcome(
                ok=False,
                error=f"binance_gateway_error:{type(exc).__name__}:{str(exc)[:160]}",
            )
        bars = []
        for r in raw if isinstance(raw, list) else []:
            if isinstance(r, (list, tuple)) and len(r) >= 11:
                bars.append(
                    {
                        "open_time": int(r[0]),
                        "open": float(r[1]),
                        "high": float(r[2]),
                        "low": float(r[3]),
                        "close": float(r[4]),
                        "quote_volume": float(r[7]),
                        "taker_buy_quote": float(r[10]),
                    }
                )
        return ToolOutcome(
            ok=True,
            result={"symbol": symbol, "interval": interval, "count": len(bars), "bars": bars},
            citations=[
                {
                    "source": "binance:fapi/klines",
                    "detail": f"{symbol} {interval} x{limit}",
                    "fetched_at": now,
                }
            ],
            summary=f"{len(bars)} nến {interval}",
        )

    async def _tool_fetch_external_market(self, args: dict[str, Any]) -> ToolOutcome:
        provider = str(args.get("provider") or "").strip().lower()
        base_asset = str(args.get("base_asset") or "").strip().upper()
        if provider not in self._external_adapters:
            return ToolOutcome(ok=False, error=f"provider_unavailable:{provider}")
        if not base_asset:
            return ToolOutcome(ok=False, error="missing_base_asset")
        adapter = self._external_adapters[provider]
        now = self._clock()
        context = AssetContext(
            base_asset=base_asset,
            normalized_base=str(args.get("normalized_base") or base_asset).upper(),
            chain_id=args.get("chain_id"),
            contract_address=args.get("contract_address"),
        )
        try:
            mapping = await adapter.resolve(context)
            if mapping.match_status != "matched":
                return ToolOutcome(
                    ok=True,
                    result={
                        "provider": provider,
                        "base_asset": base_asset,
                        "match_status": mapping.match_status,
                        "note": mapping.note,
                        "missing_data": [f"{provider}_{mapping.match_status}"],
                        "fetched_at": now,
                    },
                    citations=[{"source": provider, "detail": base_asset, "fetched_at": now}],
                    summary=f"mapping {mapping.match_status}",
                )
            if provider == "coinpaprika":
                fresh = await adapter.fetch(str(mapping.external_id), fetched_at=now)
            else:
                fresh = await adapter.fetch(mapping, fetched_at=now)
        except Exception as exc:
            self.tool_errors_total += 1
            return ToolOutcome(ok=False, error=f"provider_error:{type(exc).__name__}:{str(exc)[:160]}")
        return ToolOutcome(
            ok=True,
            result={
                "provider": provider,
                "base_asset": base_asset,
                "match_status": fresh.match_status,
                "fetched_at": fresh.fetched_at,
                "summary": fresh.summary,
                "venues": fresh.venues,
                "dex_pools": fresh.dex_pools,
                "missing_data": fresh.missing_data,
            },
            citations=[{"source": provider, "detail": base_asset, "fetched_at": fresh.fetched_at}],
            summary=f"{provider} ok",
        )

    def _web_client(self, timeout: float) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(timeout, connect=min(5.0, timeout)),
            "follow_redirects": False,
            "headers": {"User-Agent": WEB_USER_AGENT},
        }
        if self._web_transport is not None:
            kwargs["transport"] = self._web_transport
        return httpx.AsyncClient(**kwargs)

    async def _tool_web_search(self, args: dict[str, Any]) -> ToolOutcome:
        settings = self._settings_provider()
        if not settings.ai_chat_web_enabled:
            return ToolOutcome(ok=False, error="web_disabled")
        query = str(args.get("query") or "").strip()
        if not query:
            return ToolOutcome(ok=False, error="empty_query")
        limit = max(1, min(10, int(args.get("limit") or 5)))
        now = self._clock()
        timeout = float(settings.external_timeout_sec)
        try:
            async with self._web_client(timeout) as client:
                res = await client.get(self._search_url, params={"q": query})
            if res.status_code >= 400:
                self.tool_errors_total += 1
                return ToolOutcome(ok=False, error=f"web_search_http_{res.status_code}")
            results = parse_web_search_html(res.text, limit=limit)
        except Exception as exc:
            self.tool_errors_total += 1
            return ToolOutcome(ok=False, error=f"web_search_error:{type(exc).__name__}")
        return ToolOutcome(
            ok=True,
            result={"query": query, "results": results, "fetched_at": now},
            citations=[
                {"source": "web_search", "url": r["url"], "title": r["title"], "fetched_at": now}
                for r in results
            ],
            summary=f"{len(results)} kết quả web",
        )

    async def _fetch_url_text(self, url: str, *, max_chars: int) -> tuple[dict[str, Any] | None, str | None]:
        settings = self._settings_provider()
        if not settings.ai_chat_web_enabled:
            return None, "web_disabled"
        current = url
        timeout = float(settings.external_timeout_sec)
        async with self._web_client(timeout) as client:
            for _ in range(4):
                parsed = urlparse(current)
                if parsed.scheme not in ("http", "https"):
                    return None, "bad_url_scheme"
                if parsed.port not in (None, 80, 443):
                    return None, "port_blocked"
                ok, err = await asyncio.to_thread(
                    _host_is_public, parsed.hostname or "", self._host_resolver
                )
                if not ok:
                    return None, err
                async with client.stream("GET", current) as res:
                    if res.status_code in (301, 302, 303, 307, 308):
                        loc = res.headers.get("location")
                        if not loc:
                            return None, "redirect_without_location"
                        from urllib.parse import urljoin

                        current = urljoin(current, loc)
                        continue
                    if res.status_code >= 400:
                        return None, f"http_{res.status_code}"
                    chunks: list[bytes] = []
                    total = 0
                    truncated_bytes = False
                    async for part in res.aiter_bytes():
                        if not part:
                            continue
                        remaining = MAX_FETCH_BYTES - total
                        if len(part) > remaining:
                            chunks.append(part[:remaining])
                            total = MAX_FETCH_BYTES
                            truncated_bytes = True
                            break
                        chunks.append(part)
                        total += len(part)
                    content = b"".join(chunks)
                    ctype = (res.headers.get("content-type") or "").lower()
                    if "html" in ctype or b"<html" in content[:500].lower():
                        text_out = html_to_text(content.decode("utf-8", errors="replace"))
                    else:
                        text_out = content.decode("utf-8", errors="replace")
                    truncated_chars = len(text_out) > max_chars
                    if truncated_chars:
                        text_out = text_out[:max_chars] + "…(truncated)"
                    return {
                        "url": str(res.url),
                        "status_code": res.status_code,
                        "content_type": ctype,
                        "text": text_out,
                        "truncated": truncated_bytes or truncated_chars,
                    }, None
        return None, "too_many_redirects"

    async def _tool_web_fetch(self, args: dict[str, Any]) -> ToolOutcome:
        url = str(args.get("url") or "").strip()
        if not url:
            return ToolOutcome(ok=False, error="empty_url")
        max_chars = max(500, min(MAX_FETCH_CHARS, int(args.get("max_chars") or 8000)))
        now = self._clock()
        try:
            data, err = await self._fetch_url_text(url, max_chars=max_chars)
        except Exception as exc:
            self.tool_errors_total += 1
            return ToolOutcome(ok=False, error=f"web_fetch_error:{type(exc).__name__}")
        if err is not None or data is None:
            self.tool_errors_total += 1
            return ToolOutcome(ok=False, error=err or "web_fetch_failed")
        data["fetched_at"] = now
        return ToolOutcome(
            ok=True,
            result=data,
            citations=[{"source": "web_fetch", "url": data["url"], "fetched_at": now}],
            summary=f"fetch {len(data['text'])} chars",
        )


# ---------------------------------------------------------------------------
# Chat persistence + service
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class ChatSessionView:
    id: int
    title: str
    model: str | None
    system_prompt_version: str | None
    summary: str | None
    created_at: int
    updated_at: int


@dataclass(slots=True)
class ChatMessageView:
    id: int
    session_id: int
    role: str
    content: str | None
    tool_calls: list[dict[str, Any]] | None
    citations: list[dict[str, Any]] | None
    model: str | None
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: float | None
    created_at: int


class ChatRepository(Protocol):
    async def list_sessions(self, limit: int = 50) -> list[ChatSessionView]: ...

    async def create_session(self, *, title: str, model: str, prompt_version: str, now: int) -> ChatSessionView: ...

    async def get_session(self, session_id: int) -> ChatSessionView | None: ...

    async def rename_session(self, session_id: int, title: str, *, now: int) -> ChatSessionView | None: ...

    async def delete_session(self, session_id: int) -> bool: ...

    async def list_messages(self, session_id: int, limit: int = 100) -> list[ChatMessageView]: ...

    async def save_message(
        self,
        *,
        session_id: int,
        role: str,
        content: str | None,
        tool_calls: list[dict[str, Any]] | None,
        citations: list[dict[str, Any]] | None,
        model: str | None,
        tokens_in: int | None,
        tokens_out: int | None,
        cost_usd: float | None,
        created_at: int,
    ) -> int: ...

    async def save_tool_call(
        self,
        *,
        session_id: int,
        message_id: int | None,
        tool_name: str,
        args: dict[str, Any] | None,
        result_summary: str | None,
        duration_ms: int | None,
        ok: bool,
        error: str | None,
        created_at: int,
    ) -> int: ...

    async def touch_session(self, session_id: int, *, now: int) -> None: ...

    async def count_chat_calls_today(self, day_start_ms: int) -> int: ...


class SqlChatRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_sessions(self, limit: int = 50) -> list[ChatSessionView]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(AiChatSession)
                    .order_by(AiChatSession.updated_at.desc(), AiChatSession.id.desc())
                    .limit(limit)
                )
            ).scalars().all()
            return [_session_view(r) for r in rows]

    async def create_session(
        self, *, title: str, model: str, prompt_version: str, now: int
    ) -> ChatSessionView:
        async with self._session_factory() as session:
            row = AiChatSession(
                title=title[:255] if title.strip() else "Cuộc trò chuyện mới",
                model=model,
                system_prompt_version=prompt_version,
                summary=None,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            return _session_view(row)

    async def get_session(self, session_id: int) -> ChatSessionView | None:
        async with self._session_factory() as session:
            row = await session.get(AiChatSession, session_id)
            return _session_view(row) if row is not None else None

    async def rename_session(
        self, session_id: int, title: str, *, now: int
    ) -> ChatSessionView | None:
        async with self._session_factory() as session:
            row = await session.get(AiChatSession, session_id)
            if row is None:
                return None
            row.title = title.strip()[:255] or row.title
            row.updated_at = now
            await session.commit()
            return _session_view(row)

    async def delete_session(self, session_id: int) -> bool:
        async with self._session_factory() as session:
            row = await session.get(AiChatSession, session_id)
            if row is None:
                return False
            await session.execute(
                delete(AiChatMessage).where(AiChatMessage.session_id == session_id)
            )
            await session.execute(
                delete(AiChatToolCall).where(AiChatToolCall.session_id == session_id)
            )
            await session.delete(row)
            await session.commit()
            return True

    async def list_messages(self, session_id: int, limit: int = 100) -> list[ChatMessageView]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(AiChatMessage)
                    .where(AiChatMessage.session_id == session_id)
                    .order_by(AiChatMessage.id.desc())
                    .limit(limit)
                )
            ).scalars().all()
            rows = list(reversed(rows))
            return [_message_view(r) for r in rows]

    async def save_message(
        self,
        *,
        session_id: int,
        role: str,
        content: str | None,
        tool_calls: list[dict[str, Any]] | None,
        citations: list[dict[str, Any]] | None,
        model: str | None,
        tokens_in: int | None,
        tokens_out: int | None,
        cost_usd: float | None,
        created_at: int,
    ) -> int:
        async with self._session_factory() as session:
            row = AiChatMessage(
                session_id=session_id,
                role=role,
                content=content,
                tool_calls=tool_calls,
                citations=citations,
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=cost_usd,
                created_at=created_at,
            )
            session.add(row)
            await session.flush()
            await session.commit()
            m = AiChatMessage(
                id=row.id,
                session_id=session_id,
                role=role,
                content=content,
                tool_calls=tool_calls,
                citations=citations,
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=cost_usd,
                created_at=created_at,
            )
            return int(m.id)

    async def save_tool_call(
        self,
        *,
        session_id: int,
        message_id: int | None,
        tool_name: str,
        args: dict[str, Any] | None,
        result_summary: str | None,
        duration_ms: int | None,
        ok: bool,
        error: str | None,
        created_at: int,
    ) -> int:
        async with self._session_factory() as session:
            row = AiChatToolCall(
                session_id=session_id,
                message_id=message_id,
                tool_name=tool_name,
                args=args,
                result_summary=(result_summary or "")[:2000],
                duration_ms=duration_ms,
                ok=ok,
                error=(error or "")[:1000] if error else None,
                created_at=created_at,
            )
            session.add(row)
            await session.flush()
            await session.commit()
            return int(row.id)

    async def touch_session(self, session_id: int, *, now: int) -> None:
        async with self._session_factory() as session:
            row = await session.get(AiChatSession, session_id)
            if row is not None:
                row.updated_at = now
                await session.commit()

    async def count_chat_calls_today(self, day_start_ms: int) -> int:
        async with self._session_factory() as session:
            assistant_messages = int(
                (
                    await session.scalar(
                        select(func.count())
                        .select_from(AiChatMessage)
                        .where(
                            AiChatMessage.role == "assistant",
                            AiChatMessage.created_at >= day_start_ms,
                        )
                    )
                )
                or 0
            )
            failed_calls = int(
                (
                    await session.scalar(
                        select(func.count())
                        .select_from(AiChatToolCall)
                        .where(
                            AiChatToolCall.tool_name == "chat_stream",
                            AiChatToolCall.ok.is_(False),
                            AiChatToolCall.created_at >= day_start_ms,
                        )
                    )
                )
                or 0
            )
            return assistant_messages + failed_calls


def _session_view(row: AiChatSession) -> ChatSessionView:
    return ChatSessionView(
        id=int(row.id),
        title=row.title,
        model=row.model,
        system_prompt_version=row.system_prompt_version,
        summary=row.summary,
        created_at=int(row.created_at),
        updated_at=int(row.updated_at),
    )


def _message_view(row: AiChatMessage) -> ChatMessageView:
    return ChatMessageView(
        id=int(row.id),
        session_id=int(row.session_id),
        role=row.role,
        content=row.content,
        tool_calls=row.tool_calls,
        citations=row.citations,
        model=row.model,
        tokens_in=row.tokens_in,
        tokens_out=row.tokens_out,
        cost_usd=row.cost_usd,
        created_at=int(row.created_at),
    )


def serialize_session(view: ChatSessionView) -> dict[str, Any]:
    return {
        "id": view.id,
        "title": view.title,
        "model": view.model,
        "system_prompt_version": view.system_prompt_version,
        "summary": view.summary,
        "created_at": view.created_at,
        "updated_at": view.updated_at,
    }


def serialize_message(view: ChatMessageView) -> dict[str, Any]:
    return {
        "id": view.id,
        "session_id": view.session_id,
        "role": view.role,
        "content": view.content,
        "tool_calls": view.tool_calls or [],
        "citations": view.citations or [],
        "model": view.model,
        "tokens_in": view.tokens_in,
        "tokens_out": view.tokens_out,
        "cost_usd": view.cost_usd,
        "created_at": view.created_at,
    }


def load_system_prompt(settings: Settings) -> tuple[str, str]:
    """Đọc prompt vai trò từ file (tương đối ROOT_DIR), trả (content, version)."""
    rel = (settings.ai_chat_system_prompt_file or "").strip()
    content = ""
    if rel:
        try:
            from pathlib import Path

            path = Path(rel)
            if not path.is_absolute():
                path = ROOT_DIR / path
            content = path.read_text(encoding="utf-8").strip()
        except Exception:
            content = ""
    if not content:
        content = DEFAULT_CHAT_PROMPT
    version = "chat-" + hashlib.sha256(content.encode("utf-8")).hexdigest()[:10]
    return content, version


class AiChatService:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        repository: ChatRepository,
        toolbox: ChatToolbox | Any,
        *,
        ai_client: OpenCodeClient | Any | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._repo = repository
        self._toolbox = toolbox
        self._ai = ai_client or OpenCodeClient(settings_provider)
        self._clock = clock or now_ms
        self._ai_auth_blocked = False
        self._ai_cooldown_until_ms = 0
        self.chat_calls_total = 0
        self.chat_tokens_in_total = 0
        self.chat_tokens_out_total = 0
        self.chat_cost_usd_total = 0.0
        self.chat_failed_total = 0

    async def list_sessions(self) -> list[dict[str, Any]]:
        return [serialize_session(s) for s in await self._repo.list_sessions()]

    async def create_session(self, *, title: str | None = None) -> dict[str, Any]:
        settings = self._settings_provider()
        prompt, version = load_system_prompt(settings)
        _ = prompt
        view = await self._repo.create_session(
            title=(title or "").strip() or "Cuộc trò chuyện mới",
            model=settings.ai_chat_model or settings.ai_model,
            prompt_version=version,
            now=self._clock(),
        )
        return serialize_session(view)

    async def rename_session(self, session_id: int, title: str) -> dict[str, Any] | None:
        view = await self._repo.rename_session(session_id, title, now=self._clock())
        return serialize_session(view) if view is not None else None

    async def delete_session(self, session_id: int) -> bool:
        return await self._repo.delete_session(session_id)

    async def get_session(self, session_id: int) -> dict[str, Any] | None:
        view = await self._repo.get_session(session_id)
        return serialize_session(view) if view is not None else None

    async def get_messages(self, session_id: int) -> list[dict[str, Any]] | None:
        if await self._repo.get_session(session_id) is None:
            return None
        msgs = await self._repo.list_messages(session_id)
        return [serialize_message(m) for m in msgs]

    def _tool_schemas(self, settings: Settings) -> list[dict[str, Any]]:
        return build_chat_tool_schemas(web_enabled=settings.ai_chat_web_enabled)

    def _history_messages(
        self, session_messages: Sequence[ChatMessageView], *, limit: int = 30
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in session_messages[-limit:]:
            if m.role in ("user", "assistant") and (m.content or "").strip():
                out.append({"role": m.role, "content": m.content or ""})
        return out

    async def stream_message(
        self, session_id: int, content: str
    ) -> AsyncIterator[dict[str, Any]]:
        """Sinh SSE event dict cho 1 câu hỏi người dùng (free-form, tool loop, streaming)."""
        settings = self._settings_provider()
        now = self._clock()
        text_user = (content or "").strip()
        session = await self._repo.get_session(session_id)
        if session is None:
            yield {"type": "error", "detail": "session_not_found"}
            return
        if not text_user:
            yield {"type": "error", "detail": "empty_message"}
            return
        if not settings.ai_api_key.strip():
            self.chat_failed_total += 1
            yield {"type": "error", "detail": "missing_ai_key"}
            return
        if self._ai_auth_blocked:
            self.chat_failed_total += 1
            yield {"type": "error", "detail": "auth_temporarily_disabled"}
            return
        if now < self._ai_cooldown_until_ms:
            self.chat_failed_total += 1
            yield {"type": "error", "detail": "cooldown", "cooldown_until_ms": self._ai_cooldown_until_ms}
            return
        day_start = (now // DAY_MS) * DAY_MS
        calls_today = await self._repo.count_chat_calls_today(day_start)
        if settings.ai_chat_max_calls_per_day > 0 and calls_today >= settings.ai_chat_max_calls_per_day:
            self.chat_failed_total += 1
            yield {"type": "error", "detail": "daily_cap"}
            return

        prompt_text, prompt_version = load_system_prompt(settings)
        history = await self._repo.list_messages(session_id)
        # Auto-title theo câu hỏi đầu tiên nếu đang mặc định
        if session.title == "Cuộc trò chuyện mới" and not any(m.role == "user" for m in history):
            await self._repo.rename_session(session_id, text_user[:80], now=now)
        await self._repo.save_message(
            session_id=session_id,
            role="user",
            content=text_user,
            tool_calls=None,
            citations=None,
            model=None,
            tokens_in=None,
            tokens_out=None,
            cost_usd=None,
            created_at=now,
        )
        system_content = (
            prompt_text
            + "\n\n## Cấu trúc bảng dữ liệu DB hiện tại (tên bảng: các cột chính xác)\n"
            + db_schema_summary()
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_content},
            *self._history_messages(history),
            {"role": "user", "content": text_user},
        ]
        tools = self._tool_schemas(settings)
        model = settings.ai_chat_model or settings.ai_model
        max_steps = max(1, settings.ai_chat_max_tool_steps)
        session_ai_id = f"{CHAT_SESSION_PREFIX}{session_id}"
        citations_all: list[dict[str, Any]] = []
        tool_audit: list[dict[str, Any]] = []
        final_text = ""
        tokens_in = 0
        tokens_out = 0
        cost_usd = 0.0
        failed_detail: str | None = None

        for step in range(max_steps + 1):
            if step >= max_steps:
                notice = "\n\n(Đã đạt giới hạn số bước tool; trả lời dựa trên dữ liệu đã có.)"
                final_text = (final_text + notice).strip()
                yield {"type": "delta", "text": notice}
                break
            accumulated_content = ""
            tool_calls_by_index: dict[int, dict[str, Any]] = {}
            try:
                self.chat_calls_total += 1
                async for ev in self._ai.stream_chat(
                    messages,
                    session_id=session_ai_id,
                    model=model,
                    max_tokens=settings.ai_chat_max_tokens,
                    tools=tools if tools else None,
                ):
                    if ev.get("type") == "delta":
                        chunk = ev.get("text") or ""
                        accumulated_content += chunk
                        yield {"type": "delta", "text": chunk}
                    elif ev.get("type") == "tool_calls":
                        fallback_idx = (
                            max(tool_calls_by_index) + 1
                            if tool_calls_by_index
                            else 0
                        )
                        for tc in ev.get("tool_calls") or []:
                            if not isinstance(tc, Mapping):
                                continue
                            raw_index = tc.get("index")
                            if raw_index is not None:
                                idx = int(raw_index)
                            else:
                                idx = fallback_idx
                                fallback_idx += 1
                            entry = tool_calls_by_index.setdefault(
                                idx,
                                {
                                    "id": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                },
                            )
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if isinstance(fn, Mapping):
                                if fn.get("name"):
                                    entry["function"]["name"] += str(fn["name"])
                                if fn.get("arguments") is not None:
                                    entry["function"]["arguments"] += str(fn["arguments"])
                    elif ev.get("type") == "usage":
                        if isinstance(ev.get("tokens_in"), int):
                            tokens_in += int(ev["tokens_in"])
                        if isinstance(ev.get("tokens_out"), int):
                            tokens_out += int(ev["tokens_out"])
                        if isinstance(ev.get("cost_usd"), (int, float)):
                            cost_usd += float(ev["cost_usd"])
            except AiProviderError as exc:
                failed_detail = str(exc)
                self.chat_failed_total += 1
                if exc.kind == "auth":
                    self._ai_auth_blocked = True
                elif exc.kind == "rate_limit":
                    wait_s = exc.retry_after_s or 60
                    self._ai_cooldown_until_ms = now + max(1, int(wait_s)) * 1000
                yield {"type": "error", "detail": failed_detail}
                break
            except Exception as exc:
                failed_detail = f"{type(exc).__name__}"
                self.chat_failed_total += 1
                yield {"type": "error", "detail": failed_detail}
                break

            if failed_detail:
                break
            tool_calls = [tool_calls_by_index[i] for i in sorted(tool_calls_by_index)]
            if not tool_calls:
                final_text += accumulated_content
                break
            # Assistant message yêu cầu gọi tool (giữ trong context lượt này, không lưu DB).
            messages.append(
                {
                    "role": "assistant",
                    "content": accumulated_content or None,
                    "tool_calls": tool_calls,
                }
            )
            for tc in tool_calls:
                fn = tc.get("function") or {}
                tool_name = str(fn.get("name") or "")
                raw_args = str(fn.get("arguments") or "{}")
                try:
                    parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    if not isinstance(parsed_args, dict):
                        parsed_args = {}
                except ValueError:
                    parsed_args = {}
                yield {"type": "tool_start", "name": tool_name, "args": parsed_args}
                started = time.perf_counter()
                outcome = await self._toolbox.execute(tool_name, parsed_args)
                duration_ms = int((time.perf_counter() - started) * 1000)
                if outcome.ok:
                    result_json = json.dumps(outcome.result, ensure_ascii=False, default=str)
                    tool_result_payload = result_json[:12000]
                else:
                    tool_result_payload = json.dumps(
                        {"error": outcome.error or "tool_failed"}, ensure_ascii=False
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id"),
                        "name": tool_name,
                        "content": tool_result_payload,
                    }
                )
                citations_all.extend(outcome.citations or [])
                tool_audit.append(
                    {
                        "tool_name": tool_name,
                        "args": parsed_args,
                        "result_summary": outcome.summary or "",
                        "duration_ms": duration_ms,
                        "ok": bool(outcome.ok),
                        "error": outcome.error,
                    }
                )
                yield {
                    "type": "tool_end",
                    "name": tool_name,
                    "ok": bool(outcome.ok),
                    "summary": outcome.summary or outcome.error or "",
                }
        # Dedup citations
        seen_c: set[str] = set()
        citations: list[dict[str, Any]] = []
        for c in citations_all:
            key = json.dumps(c, sort_keys=True, ensure_ascii=False, default=str)
            if key not in seen_c:
                seen_c.add(key)
                citations.append(c)
        if citations:
            yield {"type": "citations", "citations": citations}
        if final_text.strip() or failed_detail is None:
            if failed_detail is None and not final_text.strip():
                final_text = "(AI không trả về nội dung.)"
                yield {"type": "delta", "text": final_text}
            msg_id = await self._repo.save_message(
                session_id=session_id,
                role="assistant",
                content=final_text,
                tool_calls=[{"name": t["tool_name"], "ok": t["ok"]} for t in tool_audit] or None,
                citations=citations or None,
                model=model,
                tokens_in=tokens_in or None,
                tokens_out=tokens_out or None,
                cost_usd=cost_usd,
                created_at=self._clock(),
            )
            now2 = self._clock()
            for t in tool_audit:
                await self._repo.save_tool_call(
                    session_id=session_id,
                    message_id=msg_id,
                    tool_name=t["tool_name"],
                    args=t["args"],
                    result_summary=t["result_summary"],
                    duration_ms=t["duration_ms"],
                    ok=t["ok"],
                    error=t["error"],
                    created_at=now2,
                )
            await self._repo.touch_session(session_id, now=now2)
            yield {
                "type": "done",
                "message_id": msg_id,
                "model": model,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "cost_usd": cost_usd,
                "prompt_version": prompt_version,
                "tool_calls_count": len(tool_audit),
            }
            return
        # Provider lỗi: luôn ghi audit chat_stream để tính cap/ngày và debug; không tạo message rỗng.
        try:
            await self._repo.save_tool_call(
                session_id=session_id,
                message_id=None,
                tool_name="chat_stream",
                args={"user_chars": len(text_user)},
                result_summary="failed",
                duration_ms=None,
                ok=False,
                error=failed_detail or "failed",
                created_at=self._clock(),
            )
        except Exception:
            logger.exception("Save failed chat call audit error", extra={"job": "ai_chat"})
        yield {"type": "done", "error": failed_detail or "failed", "message_id": None}

    async def collect_stream(
        self, session_id: int, content: str
    ) -> list[dict[str, Any]]:
        """Helper test: gom toàn bộ SSE events."""
        events = []
        async for ev in self.stream_message(session_id, content):
            events.append(ev)
        return events
