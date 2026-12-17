"""Immutable AuditEvent domain entity."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from audit_service.domain.errors import InvalidAuditEvent

ActorRole = Literal["user", "trader", "admin", "ea_token", "system"]
AuditOutcome = Literal["success", "failure", "denied"]

VALID_ACTOR_ROLES = frozenset({"user", "trader", "admin", "ea_token", "system"})
VALID_OUTCOMES = frozenset({"success", "failure", "denied"})
MAX_USER_AGENT_LENGTH = 256


def _ensure_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class AuditEvent:
    """Append-only audit trail entry."""

    event_id: str
    user_id: str | None
    actor_role: ActorRole
    service: str
    action: str
    resource_type: str
    resource_id: str | None
    outcome: AuditOutcome
    request_id: str | None
    client_ip: str | None
    user_agent: str | None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def create(
        cls,
        *,
        user_id: str | None,
        actor_role: ActorRole,
        service: str,
        action: str,
        resource_type: str,
        outcome: AuditOutcome,
        resource_id: str | None = None,
        request_id: str | None = None,
        client_ip: str | None = None,
        user_agent: str | None = None,
        metadata: dict[str, Any] | None = None,
        created_at: datetime | None = None,
        event_id: str | None = None,
    ) -> AuditEvent:
        if actor_role not in VALID_ACTOR_ROLES:
            raise InvalidAuditEvent(f"Invalid actor_role: {actor_role!r}")
        if outcome not in VALID_OUTCOMES:
            raise InvalidAuditEvent(f"Invalid outcome: {outcome!r}")
        clean_service = service.strip()
        clean_action = action.strip()
        clean_resource_type = resource_type.strip()
        if not clean_service or not clean_action or not clean_resource_type:
            raise InvalidAuditEvent("service, action, and resource_type must be non-empty")

        resolved_id = event_id or str(uuid.uuid4())
        try:
            parsed = uuid.UUID(resolved_id)
        except ValueError as exc:
            raise InvalidAuditEvent("event_id must be a valid UUID") from exc
        if parsed.version != 4:
            raise InvalidAuditEvent("event_id must be a UUIDv4")

        truncated_ua = user_agent[:MAX_USER_AGENT_LENGTH] if user_agent else None
        return cls(
            event_id=str(parsed),
            user_id=user_id,
            actor_role=actor_role,
            service=clean_service,
            action=clean_action,
            resource_type=clean_resource_type,
            resource_id=resource_id,
            outcome=outcome,
            request_id=request_id,
            client_ip=client_ip,
            user_agent=truncated_ua,
            metadata=dict(metadata or {}),
            created_at=_ensure_utc(created_at),
        )
