"""Per-request and per-process observability context variables."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
http_method_var: ContextVar[str | None] = ContextVar("http_method", default=None)
http_path_var: ContextVar[str | None] = ContextVar("http_path", default=None)
service_name_var: ContextVar[str] = ContextVar("service_name", default="service")
client_ip_var: ContextVar[str | None] = ContextVar("client_ip", default=None)
user_agent_var: ContextVar[str | None] = ContextVar("user_agent", default=None)
# Shared mutable ASGI scope["state"] so sync FastAPI dependencies running in threadpools
# can propagate user_id back to the event-loop middleware and route handlers.
_request_state_var: ContextVar[dict[str, Any] | None] = ContextVar("_request_state", default=None)


def get_request_id() -> str | None:
    rid = request_id_var.get()
    if rid is not None:
        return rid
    state = _request_state_var.get()
    return state.get("request_id") if state is not None else None


def set_request_id(request_id: str | None) -> Token[str | None]:
    state = _request_state_var.get()
    if state is not None:
        state["request_id"] = request_id
    return request_id_var.set(request_id)


def get_user_id() -> str | None:
    uid = user_id_var.get()
    if uid is not None:
        return uid
    state = _request_state_var.get()
    return state.get("user_id") if state is not None else None


def set_user_id(user_id: str | None) -> Token[str | None]:
    state = _request_state_var.get()
    if state is not None:
        state["user_id"] = user_id
    return user_id_var.set(user_id)


def get_http_method() -> str | None:
    return http_method_var.get()


def set_http_method(method: str | None) -> Token[str | None]:
    return http_method_var.set(method)


def get_http_path() -> str | None:
    return http_path_var.get()


def set_http_path(path: str | None) -> Token[str | None]:
    return http_path_var.set(path)


def get_service_name() -> str:
    return service_name_var.get()


def set_service_name(service_name: str) -> Token[str]:
    return service_name_var.set(service_name)


def get_client_ip() -> str | None:
    return client_ip_var.get()


def set_client_ip(client_ip: str | None) -> Token[str | None]:
    return client_ip_var.set(client_ip)


def get_user_agent() -> str | None:
    return user_agent_var.get()


def set_user_agent(user_agent: str | None) -> Token[str | None]:
    return user_agent_var.set(user_agent)
