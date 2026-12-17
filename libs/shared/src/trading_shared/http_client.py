"""Shared outbound httpx helpers that propagate correlation headers across services."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from trading_shared.context import get_request_id
from trading_shared.request_id import HEADER as REQUEST_ID_HEADER


def outbound_trace_headers(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return headers enriched with ``X-Request-ID`` from the active request context."""
    headers = dict(extra) if extra is not None else {}
    has_request_id = any(key.lower() == REQUEST_ID_HEADER.lower() for key in headers)
    if not has_request_id:
        request_id = get_request_id()
        if request_id:
            headers[REQUEST_ID_HEADER] = request_id
    # Level 2 OTel hook: inject W3C ``traceparent`` / ``tracestate`` headers here.
    return headers


async def _inject_request_trace_headers(request: httpx.Request) -> None:
    if REQUEST_ID_HEADER not in request.headers:
        request_id = get_request_id()
        if request_id:
            request.headers[REQUEST_ID_HEADER] = request_id
    # Level 2 OTel hook: inject W3C ``traceparent`` via OpenTelemetry propagator here.


def create_async_client(**kwargs: Any) -> httpx.AsyncClient:
    """Create an ``httpx.AsyncClient`` that automatically propagates ``X-Request-ID``."""
    raw_hooks = kwargs.pop("event_hooks", None)
    event_hooks: dict[str, list[Any]] = {
        key: list(value) for key, value in (raw_hooks or {}).items()
    }
    request_hooks = event_hooks.setdefault("request", [])
    request_hooks.append(_inject_request_trace_headers)
    return httpx.AsyncClient(event_hooks=event_hooks, **kwargs)
