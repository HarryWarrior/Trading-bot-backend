"""Request id propagation, context binding, and structured HTTP access logging."""

from __future__ import annotations

import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from trading_shared.context import (
    _request_state_var,
    client_ip_var,
    get_user_id,
    http_method_var,
    http_path_var,
    request_id_var,
    user_agent_var,
    user_id_var,
)

HEADER = "X-Request-ID"
SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_USER_AGENT_LENGTH = 256

access_logger = logging.getLogger("trading_shared.access")


def resolve_request_id(raw: str | None) -> str:
    """Return ``raw`` if it matches the safe identifier regex, else a fresh UUID hex."""
    if raw and SAFE_REQUEST_ID_RE.fullmatch(raw):
        return raw
    return uuid.uuid4().hex


def _extract_client_ip(headers: Headers, scope: Scope) -> str | None:
    forwarded_for = headers.get("x-forwarded-for")
    if forwarded_for:
        first = forwarded_for.split(",", 1)[0].strip()
        if first:
            return first
    real_ip = headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()
    client = scope.get("client")
    if isinstance(client, tuple | list) and client:
        return str(client[0])
    return None


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = resolve_request_id(headers.get(HEADER))
        method = str(scope.get("method") or "")
        path = str(scope.get("path") or "")
        client_ip = _extract_client_ip(headers, scope)
        raw_ua = headers.get("user-agent")
        user_agent = raw_ua[:MAX_USER_AGENT_LENGTH] if raw_ua else None

        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["user_id"] = None

        state_tok = _request_state_var.set(state)
        rid_tok = request_id_var.set(request_id)
        uid_tok = user_id_var.set(None)
        method_tok = http_method_var.set(method or None)
        path_tok = http_path_var.set(path or None)
        ip_tok = client_ip_var.set(client_ip)
        ua_tok = user_agent_var.set(user_agent)

        status_code = 500
        start = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                MutableHeaders(scope=message)[HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            log_level = logging.DEBUG if method == "GET" and path == "/health" else logging.INFO
            access_logger.log(
                log_level,
                "HTTP %s %s -> %s (%.2fms)",
                method,
                path,
                status_code,
                duration_ms,
                extra={
                    "request_id": request_id,
                    "user_id": get_user_id(),
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            user_agent_var.reset(ua_tok)
            client_ip_var.reset(ip_tok)
            http_path_var.reset(path_tok)
            http_method_var.reset(method_tok)
            user_id_var.reset(uid_tok)
            request_id_var.reset(rid_tok)
            _request_state_var.reset(state_tok)
