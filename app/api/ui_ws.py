"""Broadcaster nội bộ + handler /ws/live (P2-D2)."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import logging
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)


class LiveBroadcaster:
    """Phát snapshot mới nhất tới client; client chậm chỉ nhận frame mới nhất."""

    def __init__(self, max_queue: int = 1) -> None:
        self._clients: set[asyncio.Queue[dict[str, Any]]] = set()
        self._max_queue = max_queue
        self._lock = asyncio.Lock()

    @property
    def connection_count(self) -> int:
        return len(self._clients)

    async def register(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=self._max_queue
        )
        async with self._lock:
            self._clients.add(queue)
        return queue

    async def unregister(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        async with self._lock:
            self._clients.discard(queue)

    def publish(self, message: dict[str, Any]) -> None:
        for queue in list(self._clients):
            if queue.full():
                try:
                    queue.get_nowait()  # drop frame cũ
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass


def _parse_basic(header_value: str | None) -> tuple[str, str] | None:
    if not header_value:
        return None
    scheme, sep, token = header_value.partition(" ")
    if not sep or scheme.lower() != "basic" or not token.strip():
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    if ":" not in decoded:
        return None
    return tuple(decoded.split(":", 1))  # type: ignore[return-value]


def _validate(header_value: str | None, username: str, password: str) -> bool:
    parsed = _parse_basic(header_value)
    if parsed is None:
        return False
    user, pw = parsed
    return bool(
        hmac.compare_digest(user.encode(), username.encode())
        and hmac.compare_digest(pw.encode(), password.encode())
    )


async def websocket_live_endpoint(websocket: WebSocket) -> None:
    """WS /ws/live: auth Basic (header hoặc query ?auth=base64) + đẩy snapshot."""
    manager = websocket.app.state.settings_manager
    current = manager.current
    header = websocket.headers.get("authorization")
    if not _validate(header, current.web_username, current.web_password):
        auth_query = websocket.query_params.get("auth")
        if auth_query and _validate(
            f"Basic {auth_query}", current.web_username, current.web_password
        ):
            pass
        else:
            await websocket.close(code=1008)
            return
    broadcaster = getattr(websocket.app.state, "broadcaster", None)
    if broadcaster is None:
        await websocket.close(code=1011)
        return
    await websocket.accept()
    queue = await broadcaster.register()
    try:
        while True:
            get_task = asyncio.create_task(queue.get())
            recv_task = asyncio.create_task(websocket.receive_text())
            done, pending = await asyncio.wait(
                {get_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if recv_task in done:
                try:
                    recv_task.result()
                except WebSocketDisconnect:
                    break
                except Exception:
                    break
            if get_task in done:
                message = get_task.result()
                await websocket.send_json(message)
            else:
                get_task.cancel()
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("ws/live error", extra={"job": "ws_live"})
    finally:
        await broadcaster.unregister(queue)
