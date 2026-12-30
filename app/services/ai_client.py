"""Client OpenCode Go dùng chung cho AI brief (P6-07) và AI Chat (P6-14).

- Endpoint: POST {AI_BASE_URL}/openai/v1/chat/completions (OpenAI Chat Completions compatible).
- Header: Authorization: Bearer <AI_API_KEY>, x-opencode-session stable, User-Agent pump-short-radar/1.0.
- Parse choices[0].message.content (bỏ reasoning_content) + tool_calls + usage/cost.
- Không log/không trả key; lỗi trả status an toàn để caller xử lý fail-open/cooldown.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any

import httpx

from app.config import Settings

USER_AGENT = "pump-short-radar/1.0"
ANALYSIS_SESSION_PREFIX = "ses_pumpshort_"
CHAT_SESSION_PREFIX = "ses_pumpshort_chat_"


def now_ms() -> int:
    return int(time.time() * 1000)


class AiProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_s: int | None = None,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.kind = kind


def parse_retry_after_s(value: str | None) -> int | None:
    if not value:
        return None
    try:
        v = int(float(value.strip()))
        return v if v >= 1 else None
    except (TypeError, ValueError):
        return None


class OpenCodeClient:
    def __init__(
        self,
        settings_provider: Callable[[], Settings],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._transport = transport
        self._clock = clock or now_ms

    def _url(self, settings: Settings) -> str:
        return settings.ai_base_url.rstrip("/") + "/openai/v1/chat/completions"

    def _headers(self, settings: Settings, session_id: str) -> dict[str, str]:
        key = settings.ai_api_key.strip()
        if not key:
            raise AiProviderError("missing_ai_key", kind="missing_key")
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "x-opencode-session": session_id,
            "User-Agent": USER_AGENT,
        }

    def _client_kwargs(
        self, settings: Settings, *, timeout: float
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(timeout, connect=min(8.0, timeout)),
            "follow_redirects": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return kwargs

    @staticmethod
    def _raise_for_status(res: httpx.Response) -> None:
        if res.status_code == 200:
            return
        retry_after = parse_retry_after_s(res.headers.get("retry-after"))
        if res.status_code in (401, 403):
            raise AiProviderError(
                f"Xác thực OpenCode Go thất bại HTTP {res.status_code}",
                status_code=res.status_code,
                kind="auth",
            )
        if res.status_code == 402:
            raise AiProviderError(
                "OpenCode Go hết balance/quota (HTTP 402)",
                status_code=402,
                kind="payment",
            )
        if res.status_code == 429:
            raise AiProviderError(
                "OpenCode Go rate limit/allowance (HTTP 429)",
                status_code=429,
                retry_after_s=retry_after,
                kind="rate_limit",
            )
        raise AiProviderError(
            f"OpenCode Go HTTP {res.status_code}",
            status_code=res.status_code,
            kind="http",
        )

    @staticmethod
    def _extract_usage(data: Mapping[str, Any]) -> dict[str, Any]:
        usage = data.get("usage") if isinstance(data.get("usage"), Mapping) else {}
        cost = usage.get("cost")
        if cost is None:
            cost = data.get("cost")
        try:
            cost_val = float(cost) if cost is not None else None
        except (TypeError, ValueError):
            cost_val = None
        return {
            "tokens_in": usage.get("prompt_tokens"),
            "tokens_out": usage.get("completion_tokens"),
            "cost_usd": cost_val,
        }

    async def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        session_id: str,
        model: str | None = None,
        max_tokens: int = 600,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        settings = self._settings_provider()
        headers = self._headers(settings, session_id)
        body: dict[str, Any] = {
            "model": model or settings.ai_model,
            "messages": [dict(m) for m in messages],
            "stream": False,
            "max_tokens": int(max_tokens),
        }
        timeout_s = timeout if timeout is not None else float(settings.ai_timeout_sec)
        try:
            async with httpx.AsyncClient(
                **self._client_kwargs(settings, timeout=timeout_s)
            ) as client:
                res = await client.post(
                    self._url(settings), headers=headers, json=body
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise AiProviderError(
                f"Lỗi mạng OpenCode Go: {type(exc).__name__}", kind="network"
            ) from exc
        self._raise_for_status(res)
        try:
            data = res.json()
        except ValueError as exc:
            raise AiProviderError("OpenCode Go trả JSON không hợp lệ", kind="parse") from exc
        choices = data.get("choices") if isinstance(data, dict) else None
        message = None
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            message = choices[0].get("message")
        if not isinstance(message, Mapping):
            raise AiProviderError("OpenCode Go thiếu choices[0].message", kind="parse")
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        if content is not None and not isinstance(content, str):
            content = str(content)
        usage = self._extract_usage(data)
        return {
            "content": content or "",
            "reasoning_content_ignored": message.get("reasoning_content") is not None,
            "tool_calls": tool_calls if isinstance(tool_calls, list) else None,
            "usage": usage,
            "model": body["model"],
            "raw_response": data,
        }

    async def stream_chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        session_id: str,
        model: str | None = None,
        max_tokens: int = 4096,
        tools: Sequence[Mapping[str, Any]] | None = None,
        timeout: float | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream SSE từ OpenCode Go; yield event dict:
        delta(text), tool_calls(list), done(content? usage), hoặc caller tự gom.
        """
        settings = self._settings_provider()
        headers = self._headers(settings, session_id)
        headers = {**headers, "Accept": "text/event-stream"}
        body: dict[str, Any] = {
            "model": model or (settings.ai_chat_model or settings.ai_model),
            "messages": [dict(m) for m in messages],
            "stream": True,
            "max_tokens": int(max_tokens),
        }
        if tools:
            body["tools"] = [dict(t) for t in tools]
        timeout_s = timeout if timeout is not None else float(settings.ai_timeout_sec)
        try:
            async with httpx.AsyncClient(
                **self._client_kwargs(settings, timeout=max(timeout_s, 60.0))
            ) as client:
                async with client.stream(
                    "POST", self._url(settings), headers=headers, json=body
                ) as res:
                    if res.status_code != 200:
                        await res.aread()
                        self._raise_for_status(res)
                    async for line in res.aiter_lines():
                        text = line.strip()
                        if not text or text.startswith(":"):
                            continue
                        if text.startswith("data:"):
                            payload = text[5:].strip()
                        else:
                            payload = text
                        if payload == "[DONE]":
                            yield {"type": "done"}
                            break
                        try:
                            event = json.loads(payload)
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        choices = event.get("choices")
                        if not isinstance(choices, list) or not choices:
                            usage = self._extract_usage(event)
                            if event.get("usage") is not None:
                                yield {"type": "usage", **usage}
                            continue
                        first = choices[0]
                        if not isinstance(first, Mapping):
                            continue
                        delta = first.get("delta") or first.get("message") or {}
                        if isinstance(delta, Mapping):
                            content = delta.get("content")
                            if isinstance(content, str) and content:
                                yield {"type": "delta", "text": content}
                            if delta.get("tool_calls"):
                                yield {
                                    "type": "tool_calls",
                                    "tool_calls": delta["tool_calls"],
                                }
                        finish = first.get("finish_reason")
                        if finish:
                            yield {"type": "finish", "finish_reason": finish}
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise AiProviderError(
                f"Lỗi mạng OpenCode Go stream: {type(exc).__name__}", kind="network"
            ) from exc
