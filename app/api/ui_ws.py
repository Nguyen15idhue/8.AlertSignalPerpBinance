"""Broadcaster nội bộ + handler /ws/live (P2-D2)."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

WS_TOKEN_TTL_MS = 5 * 60 * 1000


def make_ws_token(
    username: str, password: str, *, now_ms_value: int | None = None, ttl_ms: int = WS_TOKEN_TTL_MS
) -> str:
    """Token ngắn hạn ký HMAC bằng web_password — không lộ user:pass trong HTML/query."""
    now = int(time.time() * 1000) if now_ms_value is None else int(now_ms_value)
    payload = f"{username}:{now + ttl_ms}".encode("utf-8")
    sig = hmac.new(password.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    raw = payload + b"." + sig.encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def verify_ws_token(
    token: str | None,
    username: str,
    password: str,
    *,
    now_ms_value: int | None = None,
) -> bool:
    if not token:
        return False
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload, sig = raw.rsplit(b".", 1)
        expected = hmac.new(
            password.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest().encode("ascii")
        if not hmac.compare_digest(sig, expected):
            return False
        user, exp_text = payload.decode("utf-8").rsplit(":", 1)
        now = int(time.time() * 1000) if now_ms_value is None else int(now_ms_value)
        return user == username and int(exp_text) >= now
    except Exception:
        return False


class LiveBroadcaster:
    """Phát snapshot mới nhất tới client; client chậm chỉ nhận frame mới nhất."""

    def __init__(self, max_queue: int = 1) -> None:
        self._clients: dict[asyncio.Queue[dict[str, Any]], bool] = {}
        self._max_queue = max_queue
        self._lock = asyncio.Lock()

    @property
    def connection_count(self) -> int:
        return len(self._clients)

    @property
    def snapshot_client_count(self) -> int:
        """Số client cần snapshot đầy đủ (Dashboard); signals/khác chỉ nhận event signal."""
        return sum(1 for include in self._clients.values() if include)

    async def register(
        self, *, include_snapshots: bool = True
    ) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=self._max_queue
        )
        async with self._lock:
            self._clients[queue] = bool(include_snapshots)
        return queue

    async def unregister(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        async with self._lock:
            self._clients.pop(queue, None)

    def publish(self, message: dict[str, Any]) -> None:
        is_snapshot = message.get("type") == "snapshot"
        for queue, include_snapshots in list(self._clients.items()):
            if is_snapshot and not include_snapshots:
                continue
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
        token = websocket.query_params.get("token") or websocket.query_params.get("auth")
        if not verify_ws_token(
            token, current.web_username, current.web_password
        ):
            # Hỗ trợ test/legacy: ?auth=<base64 user:pass> (không khuyến nghị, sẽ bị che log)
            if not (token and _validate(f"Basic {token}", current.web_username, current.web_password)):
                await websocket.close(code=1008)
                return
    broadcaster = getattr(websocket.app.state, "broadcaster", None)
    if broadcaster is None:
        await websocket.close(code=1011)
        return
    await websocket.accept()
    include_snapshots = websocket.query_params.get("snapshots") != "0"
    queue = await broadcaster.register(include_snapshots=include_snapshots)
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
