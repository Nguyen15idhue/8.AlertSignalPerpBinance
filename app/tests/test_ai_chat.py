from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.config import ROOT_DIR, Settings
from app.services.ai_chat import (
    AiChatService,
    ChatMessageView,
    ChatSessionView,
    ChatToolbox,
    ToolOutcome,
    build_chat_tool_schemas,
    html_to_text,
    load_system_prompt,
    parse_web_search_html,
    validate_readonly_sql,
)
from app.services.ai_client import AiProviderError, OpenCodeClient
from app.services.external_data import AssetContext, MappingResult, ProviderResult

ENV_EXAMPLE = ROOT_DIR / ".env.example"
NOW = 1_800_000_000_000


def make_settings(**overrides):
    base = {
        "telegram_chat_id": "chat-test",
        "ai_api_key": "oc_sk_chat_secret",
        "ai_base_url": "https://go.test",
        "ai_model": "deepseek-v4.1-flash",
        "ai_timeout_sec": 5,
        "enable_ai_chat": True,
        "ai_chat_max_tokens": 2048,
        "ai_chat_max_tool_steps": 6,
        "ai_chat_web_enabled": True,
        "ai_chat_max_calls_per_day": 300,
        "ai_chat_system_prompt_file": "docs/prompts/ai_chat_system.md",
    }
    base.update(overrides)
    return Settings(_env_file=str(ENV_EXAMPLE), **base)


def test_system_prompt_role_only_and_tools_schema():
    settings = make_settings()
    prompt, version = load_system_prompt(settings)
    assert "Pump-Short Radar" in prompt
    assert "nguồn" in prompt.lower()
    assert "schema" not in prompt.lower()
    assert "risk_level" not in prompt
    assert version.startswith("chat-") and len(version) == 15
    # Không có rule cứng kiểu bắt buộc output JSON/risk level
    assert "json object" not in prompt.lower()
    tools = build_chat_tool_schemas(web_enabled=True)
    names = {t["function"]["name"] for t in tools}
    assert {"get_db_schema", "db_query", "get_coin_history", "get_paper_summary", "get_live_market", "fetch_binance_klines", "fetch_external_market", "web_search", "web_fetch"} <= names
    tools_off = build_chat_tool_schemas(web_enabled=False)
    names_off = {t["function"]["name"] for t in tools_off}
    assert "web_search" not in names_off and "web_fetch" not in names_off
    assert "db_query" in names_off


def test_validate_readonly_sql_guard():
    assert validate_readonly_sql("SELECT * FROM signals LIMIT 5") == "SELECT * FROM signals LIMIT 5"
    assert validate_readonly_sql("  show tables; ") == "show tables"
    assert validate_readonly_sql("EXPLAIN SELECT 1") == "EXPLAIN SELECT 1"
    assert "information_schema" in validate_readonly_sql(
        "SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE()"
    )
    for bad in [
        "INSERT INTO signals VALUES (1)",
        "UPDATE signals SET score=1",
        "DELETE FROM signals",
        "DROP TABLE signals",
        "ALTER TABLE signals ADD x INT",
        "CREATE TABLE x (id INT)",
        "TRUNCATE TABLE signals",
        "REPLACE INTO signals VALUES (1)",
        "GRANT ALL ON *.* TO x",
        "CALL some_proc()",
        "SET GLOBAL x=1",
        "SELECT * FROM mysql.user",
        "SELECT * FROM performance_schema.threads",
        "SELECT 1; DELETE FROM signals",
        "SELECT * FROM signals -- comment",
        "SELECT * FROM signals /* comment */",
        "SELECT SLEEP(10)",
        "SELECT * INTO OUTFILE '/tmp/x' FROM signals",
        "SELECT LOAD_FILE('/etc/passwd')",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "",
        "   ",
    ]:
        with pytest.raises(ValueError):
            validate_readonly_sql(bad)
    with pytest.raises(ValueError):
        validate_readonly_sql("SELECT " + "1" * 6000)


def test_html_text_and_search_parser():
    raw = "<html><body><h1>Hello</h1><script>bad()</script><p>World &amp; more</p></body></html>"
    assert html_to_text(raw) == "Hello World & more"
    results = parse_web_search_html(
        '<a class="result__a" href="https://a.test/x">Coin A &amp; news</a>'
        '<a class="result__snippet">Snippet A</a>'
        '<a class="result__a" href="//b.test/y">Coin B</a>'
        '<a class="result__snippet">Snippet B</a>',
        limit=5,
    )
    assert len(results) == 2
    assert results[0]["url"] == "https://a.test/x"
    assert results[0]["title"] == "Coin A & news"
    assert results[0]["snippet"] == "Snippet A"
    assert results[1]["url"] == "https://b.test/y"


@pytest.mark.asyncio
async def test_toolbox_web_search_fetch_ssrf_disabled_and_fail_open():
    settings = make_settings()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if "duckduckgo" in str(request.url):
            return httpx.Response(
                200,
                text='<a class="result__a" href="https://news.test/coin">News</a><a class="result__snippet">Hot coin</a>',
                headers={"content-type": "text/html"},
            )
        if str(request.url) == "https://news.test/coin":
            return httpx.Response(
                200,
                text="<html><script>x()</script><body><p>Coin pumped 20%</p></body></html>",
                headers={"content-type": "text/html"},
            )
        if str(request.url).startswith("https://news.test/redirect"):
            return httpx.Response(302, headers={"location": "https://news.test/coin"})
        if str(request.url) == "https://news.test/private-redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
        if str(request.url) == "https://slow.test/x":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(404)

    toolbox = ChatToolbox(
        lambda: settings,
        None,
        web_transport=httpx.MockTransport(handler),
        host_resolver=lambda h: ["93.184.216.34"],
        clock=lambda: NOW,
    )
    out = await toolbox.execute("web_search", {"query": "coin pump", "limit": 3})
    assert out.ok and out.result["results"][0]["url"] == "https://news.test/coin"
    assert out.citations and out.citations[0]["url"] == "https://news.test/coin"

    out2 = await toolbox.execute("web_fetch", {"url": "https://news.test/coin", "max_chars": 1000})
    assert out2.ok and "Coin pumped 20%" in out2.result["text"]
    assert "script" not in out2.result["text"]
    out3 = await toolbox.execute("web_fetch", {"url": "https://news.test/redirect"})
    assert out3.ok and out3.result["url"] == "https://news.test/coin"

    for blocked_url in [
        "http://127.0.0.1/admin",
        "http://localhost:8080/api/healthz",
        "http://10.0.0.1/x",
        "file:///etc/passwd",
        "ftp://example.com/x",
    ]:
        bad = await toolbox.execute("web_fetch", {"url": blocked_url})
        assert bad.ok is False, blocked_url
    bad_redirect = await toolbox.execute("web_fetch", {"url": "https://news.test/private-redirect"})
    assert bad_redirect.ok is False
    slow = await toolbox.execute("web_fetch", {"url": "https://slow.test/x"})
    assert slow.ok is False and "web_fetch_error" in (slow.error or "")
    # Thiếu arg / URL rỗng không throw
    assert (await toolbox.execute("web_fetch", {})).ok is False
    assert (await toolbox.execute("unknown_tool", {})).ok is False

    # web disabled → từ chối nhưng không crash
    off = make_settings(ai_chat_web_enabled=False)
    toolbox_off = ChatToolbox(lambda: off, None, web_transport=httpx.MockTransport(handler), host_resolver=lambda h: ["93.184.216.34"])
    assert (await toolbox_off.execute("web_search", {"query": "x"})).error == "web_disabled"
    assert (await toolbox_off.execute("web_fetch", {"url": "https://news.test/coin"})).ok is False


class FakeRestClient:
    def __init__(self):
        self.calls = []

    async def get_klines(self, symbol, interval="1m", limit=3, *, priority="COLD", bucket="prod", timeout=None):
        self.calls.append({"symbol": symbol, "interval": interval, "limit": limit, "priority": priority, "bucket": bucket})
        return [[NOW, "1", "2", "0.5", "1.5", "10", 0, "100", 5, "4", "50"]]


class FakeAdapter:
    def __init__(self, provider):
        self.provider = provider

    async def resolve(self, context):
        if self.provider == "dexscreener":
            return MappingResult("matched", external_id="0xabc", chain_id="bsc", contract_address="0xabc")
        return MappingResult("matched", external_id="collect", provider_symbol="COLLECT")

    async def fetch(self, arg, *, fetched_at=None):
        if self.provider == "dexscreener":
            return ProviderResult("dexscreener", "matched", fetched_at or NOW, {"dex_pool_count": 1}, dex_pools=[{"dex": "pancake", "liquidity_usd": 1000}])
        return ProviderResult("coinpaprika", "matched", fetched_at or NOW, {"total_volume_24h_usd": 100}, venues=[{"venue": "Binance", "volume_24h_usd": 100}])


@pytest.mark.asyncio
async def test_toolbox_market_binance_and_db_guard_without_session():
    settings = make_settings()
    rest = FakeRestClient()
    toolbox = ChatToolbox(
        lambda: settings,
        None,
        rest_client=rest,
        external_adapters={"coinpaprika": FakeAdapter("coinpaprika"), "dexscreener": FakeAdapter("dexscreener")},
        clock=lambda: NOW,
    )
    out = await toolbox.execute("fetch_binance_klines", {"symbol": "INITUSDT", "interval": "15m", "limit": 10})
    assert out.ok and out.result["count"] == 1
    assert rest.calls[0]["bucket"] == "adhoc" and rest.calls[0]["priority"] == "ADHOC"
    assert "binance" in out.citations[0]["source"]
    ext = await toolbox.execute("fetch_external_market", {"provider": "coinpaprika", "base_asset": "COLLECT"})
    assert ext.ok and ext.result["venues"][0]["venue"] == "Binance"
    ext2 = await toolbox.execute("fetch_external_market", {"provider": "dexscreener", "base_asset": "COLLECT", "chain_id": "bsc", "contract_address": "0xabc"})
    assert ext2.ok and ext2.result["dex_pools"][0]["dex"] == "pancake"
    assert (await toolbox.execute("fetch_external_market", {"provider": "other", "base_asset": "X"})).ok is False
    # db_query bị chặn trước khi cần DB
    blocked = await toolbox.execute("db_query", {"sql": "DELETE FROM signals"})
    assert blocked.ok is False and "read-only" in (blocked.error or "") or "không được phép" in (blocked.error or "")
    allowed = await toolbox.execute("db_query", {"sql": "SELECT COUNT(*) FROM signals"})
    assert allowed.ok is False and allowed.error == "database_unavailable"
    # get_live_market không có dữ liệu → lỗi nhẹ, không throw
    live = await toolbox.execute("get_live_market", {"symbol": "INITUSDT"})
    assert live.ok is False
    # get_db_schema trả đúng cột thật (không đoán channel/job_name)
    schema_out = await toolbox.execute("get_db_schema", {"table": "notifications"})
    assert schema_out.ok
    cols = schema_out.result["tables"][0]["columns"]
    assert "dedupe_key" in cols and "status" in cols and "error" in cols
    assert "channel" not in cols
    schema_all = await toolbox.execute("get_db_schema", {})
    assert schema_all.ok and len(schema_all.result["tables"]) >= 20
    assert (await toolbox.execute("get_db_schema", {"table": "nope"})).ok is False


class FakeMappingResult:
    def __init__(self, cols, rows):
        self._cols = cols
        self._rows = rows

    def keys(self):
        return self._cols

    def fetchmany(self, n):
        return [dict(zip(self._cols, r)) for r in self._rows[:n]]


class FakeSQLResult:
    def __init__(self, cols, rows):
        self._cols = cols
        self._rows = rows

    def mappings(self):
        return FakeMappingResult(self._cols, self._rows)


class FakeSession:
    def __init__(self, cols, rows):
        self.cols = cols
        self.rows = rows
        self.executed: list[str] = []
        self.rolled_back = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, stmt):
        self.executed.append(str(stmt))
        if "START TRANSACTION READ ONLY" in str(stmt):
            return FakeSQLResult([], [])
        return FakeSQLResult(self.cols, self.rows)

    async def rollback(self):
        self.rolled_back += 1


@pytest.mark.asyncio
async def test_toolbox_db_query_readonly_transaction_and_row_limit():
    settings = make_settings()
    fake = FakeSession(["id", "symbol"], [[1, "BTCUSDT"], [2, "ETHUSDT"]])
    toolbox = ChatToolbox(lambda: settings, lambda: fake, clock=lambda: NOW)
    out = await toolbox.execute("db_query", {"sql": "SELECT id, symbol FROM signals"})
    assert out.ok and out.result["columns"] == ["id", "symbol"]
    assert out.result["rows"] == [[1, "BTCUSDT"], [2, "ETHUSDT"]]
    assert out.result["truncated"] is False
    assert any("START TRANSACTION READ ONLY" in q for q in fake.executed)
    assert fake.rolled_back >= 1
    # Quá 500 dòng → truncated
    fake_big = FakeSession(["id"], [[i] for i in range(600)])
    toolbox_big = ChatToolbox(lambda: settings, lambda: fake_big, clock=lambda: NOW)
    big = await toolbox_big.execute("db_query", {"sql": "SELECT id FROM signals"})
    assert big.ok and big.result["row_count"] == 500 and big.result["truncated"] is True
    # Ghi/xóa bị chặn trước khi chạm DB
    fake2 = FakeSession(["id"], [[1]])
    toolbox2 = ChatToolbox(lambda: settings, lambda: fake2, clock=lambda: NOW)
    bad = await toolbox2.execute("db_query", {"sql": "UPDATE signals SET score=1"})
    assert bad.ok is False and fake2.executed == []


class FakeChatRepo:
    def __init__(self):
        self.sessions: dict[int, ChatSessionView] = {}
        self.messages: list[ChatMessageView] = []
        self.tool_calls: list[dict[str, Any]] = []
        self._sid = 0
        self._mid = 0
        self.calls_today = 0
        self.core_writes: list[str] = []

    async def list_sessions(self, limit=50):
        return sorted(self.sessions.values(), key=lambda s: (s.updated_at, s.id), reverse=True)[:limit]

    async def create_session(self, *, title, model, prompt_version, now):
        self._sid += 1
        v = ChatSessionView(id=self._sid, title=title, model=model, system_prompt_version=prompt_version, summary=None, created_at=now, updated_at=now)
        self.sessions[v.id] = v
        return v

    async def get_session(self, session_id):
        return self.sessions.get(session_id)

    async def rename_session(self, session_id, title, *, now):
        v = self.sessions.get(session_id)
        if not v:
            return None
        v = ChatSessionView(v.id, title, v.model, v.system_prompt_version, v.summary, v.created_at, now)
        self.sessions[session_id] = v
        return v

    async def delete_session(self, session_id):
        if session_id not in self.sessions:
            return False
        self.sessions.pop(session_id)
        self.messages = [m for m in self.messages if m.session_id != session_id]
        self.tool_calls = [t for t in self.tool_calls if t["session_id"] != session_id]
        return True

    async def list_messages(self, session_id, limit=100):
        return [m for m in self.messages if m.session_id == session_id][:limit]

    async def save_message(self, *, session_id, role, content, tool_calls, citations, model, tokens_in, tokens_out, cost_usd, created_at):
        self._mid += 1
        self.messages.append(ChatMessageView(self._mid, session_id, role, content, tool_calls, citations, model, tokens_in, tokens_out, cost_usd, created_at))
        return self._mid

    async def save_tool_call(self, **kw):
        self.tool_calls.append(dict(kw))
        return len(self.tool_calls)

    async def touch_session(self, session_id, *, now):
        v = self.sessions.get(session_id)
        if v:
            self.sessions[session_id] = ChatSessionView(v.id, v.title, v.model, v.system_prompt_version, v.summary, v.created_at, now)

    async def count_chat_calls_today(self, day_start_ms):
        return self.calls_today


class FakeToolbox:
    def __init__(self):
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, name, args):
        self.calls.append((name, dict(args or {})))
        return ToolOutcome(
            ok=True,
            result={"echo": name, "args": args, "data": [1, 2, 3]},
            citations=[{"source": f"db:{name}", "detail": "mock", "fetched_at": NOW}],
            summary=f"done {name}",
        )


def sse_response(*events: dict[str, Any]) -> httpx.Response:
    body = "".join(f"data: {json.dumps(ev)}\n\n" for ev in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})


@pytest.mark.asyncio
async def test_chat_stream_tool_loop_history_citations_and_no_core_writes():
    settings = make_settings(ai_chat_model="deepseek-v4.1-flash", ai_chat_max_tokens=2048)
    repo = FakeChatRepo()
    toolbox = FakeToolbox()
    requests: list[httpx.Request] = []
    step = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        step["n"] += 1
        if step["n"] == 1:
            # stream tool_calls bị chia mảnh
            return sse_response(
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "db_query", "arguments": "{\"sql\":"}}]}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "\"SELECT 1\"}"}}]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                {"usage": {"prompt_tokens": 20, "completion_tokens": 10, "cost": 0.0005}},
            )
        return sse_response(
            {"choices": [{"delta": {"content": "Đây là "}}]},
            {"choices": [{"delta": {"content": "câu trả lời có dẫn chứng."}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {"usage": {"prompt_tokens": 30, "completion_tokens": 15, "cost": 0.0007}},
        )

    ai = OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler), clock=lambda: NOW)
    service = AiChatService(lambda: settings, repo, toolbox, ai_client=ai, clock=lambda: NOW)
    sess = await service.create_session(title=None)
    sid = sess["id"]
    events = []
    async for ev in service.stream_message(sid, "Coin INITUSDT hôm nay thế nào?"):
        events.append(ev)
    types = [e["type"] for e in events]
    assert "tool_start" in types and "tool_end" in types and "delta" in types and "done" in types
    delta_text = "".join(e.get("text", "") for e in events if e["type"] == "delta")
    assert delta_text == "Đây là câu trả lời có dẫn chứng."
    assert toolbox.calls == [("db_query", {"sql": "SELECT 1"})]
    assert len(requests) == 2
    # Request 1: URL/headers/body free-form
    req1 = requests[0]
    assert str(req1.url) == "https://go.test/openai/v1/chat/completions"
    assert req1.headers["authorization"] == "Bearer oc_sk_chat_secret"
    assert req1.headers["x-opencode-session"] == f"ses_pumpshort_chat_{sid}"
    assert req1.headers["user-agent"] == "pump-short-radar/1.0"
    body1 = json.loads(req1.content)
    assert body1["model"] == "deepseek-v4.1-flash"
    assert body1["stream"] is True
    assert body1["max_tokens"] == 2048
    assert body1["tools"]
    assert body1["messages"][0]["role"] == "system"
    assert "schema" not in body1["messages"][0]["content"].lower()
    assert "- signals:" in body1["messages"][0]["content"]
    assert "- notifications:" in body1["messages"][0]["content"]
    assert body1["messages"][1] == {"role": "user", "content": "Coin INITUSDT hôm nay thế nào?"}
    # Request 2 có assistant tool_calls + tool result
    body2 = json.loads(requests[1].content)
    roles = [m["role"] for m in body2["messages"]]
    assert roles[-2:] == ["assistant", "tool"]
    assert body2["messages"][-2]["tool_calls"][0]["function"]["name"] == "db_query"
    # Lưu DB: auto-title, 2 messages user/assistant, tool_call audit, citations
    assert repo.sessions[sid].title == "Coin INITUSDT hôm nay thế nào?"
    assert [m.role for m in repo.messages] == ["user", "assistant"]
    assert "câu trả lời" in (repo.messages[1].content or "")
    assert repo.messages[1].citations[0]["source"] == "db:db_query"
    assert repo.messages[1].model == "deepseek-v4.1-flash"
    assert repo.messages[1].tokens_in == 50 and repo.messages[1].tokens_out == 25
    assert repo.messages[1].cost_usd == pytest.approx(0.0012)
    assert repo.tool_calls and repo.tool_calls[0]["tool_name"] == "db_query"
    assert repo.tool_calls[0]["ok"] is True
    assert repo.core_writes == []
    done = next(e for e in events if e["type"] == "done")
    assert done["tool_calls_count"] == 1 and done["message_id"] == repo.messages[1].id

    # Lượt 2: history gửi kèm user + assistant cũ
    def handler2(request):
        body = json.loads(request.content)
        roles2 = [m["role"] for m in body["messages"]]
        assert "assistant" in roles2 and "user" in roles2
        return sse_response({"choices": [{"delta": {"content": "Tiếp theo"}}]})

    requests.clear()
    ai2 = OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler2), clock=lambda: NOW)
    service2 = AiChatService(lambda: settings, repo, toolbox, ai_client=ai2, clock=lambda: NOW)
    events2 = []
    async for ev in service2.stream_message(sid, "Câu hỏi tiếp"):
        events2.append(ev)
    assert any(e["type"] == "delta" and e["text"] == "Tiếp theo" for e in events2)
    assert len(repo.messages) == 4


@pytest.mark.asyncio
async def test_chat_errors_auth_cooldown_cap_and_no_secret_leak():
    settings = make_settings()
    repo = FakeChatRepo()
    toolbox = FakeToolbox()

    # daily cap
    repo.calls_today = 300
    called = {"n": 0}

    def handler_ok(request):
        called["n"] += 1
        return sse_response({"choices": [{"delta": {"content": "ok"}}]})

    svc = AiChatService(lambda: settings, repo, toolbox, ai_client=OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler_ok), clock=lambda: NOW), clock=lambda: NOW)
    sess = await svc.create_session()
    evs = await svc.collect_stream(sess["id"], "hi")
    assert called["n"] == 0 and any(e.get("detail") == "daily_cap" for e in evs)

    # 401 -> auth block; gọi lại không HTTP
    repo2 = FakeChatRepo()
    calls401 = {"n": 0}

    def handler_401(request):
        calls401["n"] += 1
        return httpx.Response(401, json={"error": "bad key"})

    svc2 = AiChatService(lambda: settings, repo2, toolbox, ai_client=OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler_401), clock=lambda: NOW), clock=lambda: NOW)
    s2 = await svc2.create_session()
    ev1 = await svc2.collect_stream(s2["id"], "q1")
    ev2 = await svc2.collect_stream(s2["id"], "q2")
    assert calls401["n"] == 1
    assert any(e["type"] == "error" for e in ev1)
    assert any(e["type"] == "error" and e.get("detail") == "auth_temporarily_disabled" for e in ev2)
    # Không lộ key trong sự kiện lỗi
    assert "oc_sk_chat_secret" not in json.dumps(ev1 + ev2)

    # 429 retry-after → cooldown; gọi lại trong cooldown không HTTP
    repo3 = FakeChatRepo()
    calls429 = {"n": 0}
    clock = [NOW]

    def handler_429(request):
        calls429["n"] += 1
        return httpx.Response(429, headers={"retry-after": "20"})

    svc3 = AiChatService(lambda: settings, repo3, toolbox, ai_client=OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler_429), clock=lambda: clock[0]), clock=lambda: clock[0])
    s3 = await svc3.create_session()
    await svc3.collect_stream(s3["id"], "q1")
    clock[0] = NOW + 5000
    ev3 = await svc3.collect_stream(s3["id"], "q2")
    assert calls429["n"] == 1
    assert any(e.get("detail") == "cooldown" for e in ev3)
    clock[0] = NOW + 25_000
    await svc3.collect_stream(s3["id"], "q3")
    assert calls429["n"] == 2

    # max tool steps: model luôn trả tool_calls → dừng sau max_steps, không loop vô hạn
    settings_step = make_settings(ai_chat_max_tool_steps=2)
    repo4 = FakeChatRepo()

    def handler_loop(request):
        return sse_response(
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c", "type": "function", "function": {"name": "db_query", "arguments": "{}"}}]}}]}
        )

    svc4 = AiChatService(lambda: settings_step, repo4, toolbox, ai_client=OpenCodeClient(lambda: settings_step, transport=httpx.MockTransport(handler_loop), clock=lambda: NOW), clock=lambda: NOW)
    s4 = await svc4.create_session()
    ev4 = await svc4.collect_stream(s4["id"], "loop")
    assert any(e["type"] == "delta" and "giới hạn số bước tool" in e.get("text", "") for e in ev4)
    assert len(repo4.tool_calls) == 2

    # missing key fail-open ngay
    nokey = make_settings(ai_api_key="")
    svc5 = AiChatService(lambda: nokey, FakeChatRepo(), toolbox)
    s5 = await svc5.create_session()
    ev5 = await svc5.collect_stream(s5["id"], "hi")
    assert any(e.get("detail") == "missing_ai_key" for e in ev5)


def _auth_headers_chat():
    import base64

    token = base64.b64encode(b"admin:change_me_web_password").decode()
    return {"Authorization": f"Basic {token}"}


class _FakeDB:
    async def ping(self):
        return True

    async def count_pending_notifications(self):
        return 0

    async def close(self):
        pass


class _FakeConn:
    async def check_all(self):
        return {}

    def health_summary(self):
        return {"status": "ok"}


def test_chat_routes_auth_csrf_crud_and_sse(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    disabled_app = create_app(
        settings=make_settings(enable_ai_chat=False),
        database=_FakeDB(),
        connectivity=_FakeConn(),
        start_background=False,
    )
    with TestClient(disabled_app) as client:
        assert client.get("/chat").status_code == 401
        assert client.get("/chat", headers=_auth_headers_chat()).status_code == 404
        assert client.get("/api/chat/sessions", headers=_auth_headers_chat()).status_code == 404

    app = create_app(
        settings=make_settings(enable_ai_chat=True),
        database=_FakeDB(),
        connectivity=_FakeConn(),
        start_background=False,
    )
    repo = FakeChatRepo()
    toolbox = FakeToolbox()

    def handler(request):
        return sse_response(
            {"choices": [{"delta": {"content": "Xin chào "}}]},
            {"choices": [{"delta": {"content": "từ AI Chat."}}]},
            {"usage": {"prompt_tokens": 5, "completion_tokens": 3, "cost": 0.0001}},
        )

    settings = make_settings(enable_ai_chat=True)
    service = AiChatService(
        lambda: settings, repo, toolbox,
        ai_client=OpenCodeClient(lambda: settings, transport=httpx.MockTransport(handler), clock=lambda: NOW),
        clock=lambda: NOW,
    )
    app.state.ai_chat_service = service
    with TestClient(app) as client:
        # Trang /chat cần auth; có auth trả 200; nav có link Chat
        assert client.get("/chat").status_code == 401
        page = client.get("/chat", headers=_auth_headers_chat())
        assert page.status_code == 200 and 'href="/chat"' in page.text
        # API sessions
        assert client.get("/api/chat/sessions").status_code == 401
        assert client.get("/api/chat/sessions", headers=_auth_headers_chat()).json() == {"items": []}
        # POST thiếu CSRF header → 403
        assert client.post("/api/chat/sessions", headers=_auth_headers_chat(), json={}).status_code == 403
        csrf = {**_auth_headers_chat(), "X-Radar-Request": "web"}
        created = client.post("/api/chat/sessions", headers=csrf, json={"title": "Test session"})
        assert created.status_code == 201
        sid = created.json()["id"]
        assert created.json()["title"] == "Test session"
        # rename
        ren = client.patch(f"/api/chat/sessions/{sid}", headers=csrf, json={"title": "Đổi tên"})
        assert ren.status_code == 200 and ren.json()["title"] == "Đổi tên"
        assert client.patch(f"/api/chat/sessions/{sid}", headers=csrf, json={"title": " "}).status_code == 400
        assert client.patch("/api/chat/sessions/999", headers=csrf, json={"title": "x"}).status_code == 404
        # send message SSE
        assert client.post(f"/api/chat/sessions/{sid}/messages", headers=csrf, json={"content": " "}).status_code == 400
        assert client.post("/api/chat/sessions/999/messages", headers=csrf, json={"content": "hi"}).status_code == 404
        with client.stream("POST", f"/api/chat/sessions/{sid}/messages", headers=csrf, json={"content": "Xin chào"}) as res:
            assert res.status_code == 200
            assert "text/event-stream" in res.headers["content-type"]
            body = "".join(res.iter_text())
        assert '"type": "delta"' in body
        assert "Xin chào " in body and "từ AI Chat." in body
        assert '"type": "done"' in body
        # messages saved + history
        msgs = client.get(f"/api/chat/sessions/{sid}/messages", headers=_auth_headers_chat())
        assert msgs.status_code == 200
        items = msgs.json()["items"]
        assert [m["role"] for m in items] == ["user", "assistant"]
        assert "từ AI Chat." in items[1]["content"]
        # delete session
        assert client.delete(f"/api/chat/sessions/{sid}", headers=csrf).status_code == 200
        assert client.get(f"/api/chat/sessions/{sid}/messages", headers=_auth_headers_chat()).status_code == 404
        assert client.delete(f"/api/chat/sessions/{sid}", headers=csrf).status_code == 404
