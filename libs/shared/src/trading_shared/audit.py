"""Cross-service audit event draft, port protocol, and resilient HTTP recorder."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

from trading_shared.context import get_client_ip, get_request_id, get_user_agent
from trading_shared.http_client import create_async_client
from trading_shared.redaction import redact_mapping

logger = logging.getLogger(__name__)

AuditActorRole = Literal["user", "trader", "admin", "ea_token", "system"]
AuditOutcome = Literal["success", "failure", "denied"]

AUDIT_EVENTS_PATH = "/api/v1/audit/events"
DEFAULT_AUDIT_TIMEOUT_SECONDS = 1.5
MAX_USER_AGENT_LENGTH = 256


@dataclass(frozen=True)
class AuditEventDraft:
    """Framework-free audit event draft emitted by application use cases."""

    action: str
    service: str
    resource_type: str
    outcome: AuditOutcome
    actor_role: AuditActorRole = "system"
    user_id: str | None = None
    resource_id: str | None = None
    request_id: str | None = None
    client_ip: str | None = None
    user_agent: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AuditRecorder(Protocol):
    """Port implemented by outbound audit adapters."""

    async def record(self, event: AuditEventDraft) -> None: ...


class NoOpAuditRecorder:
    """No-op recorder for isolated unit tests or when audit URL is unconfigured."""

    async def record(self, event: AuditEventDraft) -> None:
        return None


class HttpAuditRecorder:
    """Sends audit events to ``services/audit`` over HTTP with bounded 1.5s timeout.

    Never raises on transport or HTTP failures: logs a sanitized structured ``ERROR``
    fallback to stdout containing the sanitized payload and ``request_id`` so safety-critical
    paths such as ``execution.halt`` or MT5 deal ingestion are never blocked.
    """

    def __init__(
        self,
        base_url: str,
        service_key: str,
        *,
        timeout: float = DEFAULT_AUDIT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._service_key = service_key
        self._timeout = timeout
        self._transport = transport

    async def record(self, event: AuditEventDraft) -> None:
        resolved_request_id = event.request_id if event.request_id is not None else get_request_id()
        resolved_ip = event.client_ip if event.client_ip is not None else get_client_ip()
        raw_ua = event.user_agent if event.user_agent is not None else get_user_agent()
        resolved_ua = raw_ua[:MAX_USER_AGENT_LENGTH] if raw_ua else None
        sanitized_metadata = redact_mapping(event.metadata)

        payload: dict[str, Any] = {
            "user_id": event.user_id,
            "actor_role": event.actor_role,
            "service": event.service,
            "action": event.action,
            "resource_type": event.resource_type,
            "resource_id": event.resource_id,
            "outcome": event.outcome,
            "request_id": resolved_request_id,
            "client_ip": resolved_ip,
            "user_agent": resolved_ua,
            "metadata": sanitized_metadata,
        }
        headers = {"X-Service-Key": self._service_key}
        if resolved_request_id:
            headers["X-Request-ID"] = resolved_request_id

        try:
            async with create_async_client(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(AUDIT_EVENTS_PATH, json=payload, headers=headers)
        except Exception as exc:
            logger.error(
                "Audit delivery failed (%s); emitting structured fallback",
                type(exc).__name__,
                extra={
                    "request_id": resolved_request_id,
                    "audit_fallback": payload,
                },
            )
            return

        if not response.is_success:
            logger.error(
                "Audit service rejected event with HTTP %s; emitting structured fallback",
                response.status_code,
                extra={
                    "request_id": resolved_request_id,
                    "audit_status_code": response.status_code,
                    "audit_fallback": payload,
                },
            )


def build_audit_recorder(
    audit_url: str | None,
    audit_service_key: str | None,
    *,
    timeout: float = DEFAULT_AUDIT_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AuditRecorder:
    """Return ``HttpAuditRecorder`` when both URL and key are configured, else ``NoOpAuditRecorder``."""
    if audit_url and audit_url.strip() and audit_service_key and audit_service_key.strip():
        return HttpAuditRecorder(
            audit_url.strip(),
            audit_service_key.strip(),
            timeout=timeout,
            transport=transport,
        )
    return NoOpAuditRecorder()
