"""Repository port for append-only audit events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from audit_service.domain.audit_event import AuditEvent, AuditOutcome


@dataclass(frozen=True)
class AuditQueryFilters:
    user_id: str | None = None
    request_id: str | None = None
    action: str | None = None
    service: str | None = None
    outcome: AuditOutcome | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    q: str | None = None


class AuditRepository(Protocol):
    async def append(self, event: AuditEvent) -> None: ...

    async def get_by_id(self, user_id: str, event_id: str) -> AuditEvent | None: ...

    async def list_by_user(
        self,
        user_id: str,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]: ...

    async def list_admin(
        self,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]: ...
