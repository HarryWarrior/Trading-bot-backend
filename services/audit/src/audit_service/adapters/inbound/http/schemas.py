"""HTTP schemas for the audit service."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_serializer

from audit_service.domain.audit_event import ActorRole, AuditEvent, AuditOutcome


class AuditEventIn(BaseModel):
    user_id: str | None = Field(default=None, max_length=128)
    actor_role: ActorRole = "system"
    service: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=128)
    resource_type: str = Field(min_length=1, max_length=64)
    resource_id: str | None = Field(default=None, max_length=128)
    outcome: AuditOutcome
    request_id: str | None = Field(default=None, max_length=64)
    client_ip: str | None = Field(default=None, max_length=64)
    user_agent: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class AuditEventOut(BaseModel):
    event_id: str
    user_id: str | None
    actor_role: Literal["user", "trader", "admin", "ea_token", "system"]
    service: str
    action: str
    resource_type: str
    resource_id: str | None
    outcome: Literal["success", "failure", "denied"]
    request_id: str | None
    client_ip: str | None
    user_agent: str | None
    metadata: dict[str, Any]
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        utc_dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return utc_dt.isoformat().replace("+00:00", "Z")

    @classmethod
    def from_domain(cls, event: AuditEvent) -> AuditEventOut:
        return cls(
            event_id=event.event_id,
            user_id=event.user_id,
            actor_role=event.actor_role,
            service=event.service,
            action=event.action,
            resource_type=event.resource_type,
            resource_id=event.resource_id,
            outcome=event.outcome,
            request_id=event.request_id,
            client_ip=event.client_ip,
            user_agent=event.user_agent,
            metadata=dict(event.metadata),
            created_at=event.created_at,
        )
