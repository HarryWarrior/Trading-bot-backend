"""Authenticated WebSocket delta quote stream for per-user MT5 live quotes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from trading_shared.auth import decode_access_token
from trading_shared.errors import AppError

ws_router = APIRouter(prefix="/api/v1/execution", tags=["execution-ws"])


@ws_router.websocket("/ws/quotes")
async def stream_quotes(websocket: WebSocket) -> None:
    token = websocket.query_params.get("token")
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    secret = websocket.app.state.container.settings.jwt_secret_key.get_secret_value()
    try:
        user = decode_access_token(token or "", secret)
    except AppError:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    hub = websocket.app.state.container.quote_hub
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)

    async def _push(msg: dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        await queue.put(msg)

    hub.subscribe(user.id, _push)
    await websocket.send_json({"type": "subscribed", "user_id": user.id})

    async def _sender() -> None:
        while True:
            payload = await queue.get()
            await websocket.send_json(payload)

    sender_task = asyncio.create_task(_sender())
    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        sender_task.cancel()
        hub.unsubscribe(user.id, _push)
