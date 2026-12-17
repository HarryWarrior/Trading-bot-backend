"""Fetch a single audit event strictly scoped to the owning user."""

from audit_service.application.ports.audit_repository import AuditRepository
from audit_service.domain.audit_event import AuditEvent
from audit_service.domain.errors import AuditEventNotFound


class GetAuditEvent:
    def __init__(self, repository: AuditRepository) -> None:
        self._repository = repository

    async def execute(self, user_id: str, event_id: str) -> AuditEvent:
        event = await self._repository.get_by_id(user_id, event_id)
        if event is None:
            raise AuditEventNotFound(f"Audit event {event_id} not found")
        return event
