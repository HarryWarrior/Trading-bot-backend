"""Append an immutable audit event."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from audit_service.application.ports.audit_repository import AuditRepository
from audit_service.domain.audit_event import ActorRole, AuditEvent, AuditOutcome


class RecordAuditEvent:
    def __init__(self, repository: AuditRepository) -> None:
        self._repository = repository

    async def execute(
        self,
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
    ) -> AuditEvent:
        event = AuditEvent.create(
            user_id=user_id,
            actor_role=actor_role,
            service=service,
            action=action,
            resource_type=resource_type,
            outcome=outcome,
            resource_id=resource_id,
            request_id=request_id,
            client_ip=client_ip,
            user_agent=user_agent,
            metadata=metadata,
            created_at=created_at,
        )
        await self._repository.append(event)
        return event
