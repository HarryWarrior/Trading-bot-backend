"""In-memory audit repository for unit and fast HTTP tests."""

from __future__ import annotations

from datetime import UTC
from typing import Literal

from audit_service.application.ports.audit_repository import AuditQueryFilters
from audit_service.domain.audit_event import AuditEvent


def _matches(event: AuditEvent, filters: AuditQueryFilters) -> bool:
    if filters.user_id is not None and event.user_id != filters.user_id:
        return False
    if filters.request_id is not None and event.request_id != filters.request_id:
        return False
    if filters.action is not None and event.action != filters.action:
        return False
    if filters.service is not None and event.service != filters.service:
        return False
    if filters.outcome is not None and event.outcome != filters.outcome:
        return False
    if filters.date_from is not None:
        dt_from = (
            filters.date_from.replace(tzinfo=UTC)
            if filters.date_from.tzinfo is None
            else filters.date_from.astimezone(UTC)
        )
        if event.created_at < dt_from:
            return False
    if filters.date_to is not None:
        dt_to = (
            filters.date_to.replace(tzinfo=UTC)
            if filters.date_to.tzinfo is None
            else filters.date_to.astimezone(UTC)
        )
        if event.created_at > dt_to:
            return False
    if filters.q:
        needle = filters.q.strip().lower()
        haystack = " ".join(
            part
            for part in (
                event.action,
                event.service,
                event.resource_type,
                event.resource_id or "",
                event.request_id or "",
            )
        ).lower()
        if needle not in haystack:
            return False
    return True


def _sort_key(event: AuditEvent, sort_by: str | None) -> tuple:
    if sort_by == "action":
        return (event.action, event.created_at)
    if sort_by == "service":
        return (event.service, event.created_at)
    if sort_by == "outcome":
        return (event.outcome, event.created_at)
    return (event.created_at,)


class InMemoryAuditRepository:
    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    async def append(self, event: AuditEvent) -> None:
        self._events.append(event)

    async def get_by_id(self, user_id: str, event_id: str) -> AuditEvent | None:
        return next(
            (e for e in self._events if e.user_id == user_id and e.event_id == event_id),
            None,
        )

    async def list_by_user(
        self,
        user_id: str,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]:
        scoped = AuditQueryFilters(
            user_id=user_id,
            request_id=filters.request_id,
            action=filters.action,
            service=filters.service,
            outcome=filters.outcome,
            date_from=filters.date_from,
            date_to=filters.date_to,
            q=filters.q,
        )
        return self._query(scoped, page, page_size, sort_by, sort_dir)

    async def list_admin(
        self,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]:
        return self._query(filters, page, page_size, sort_by, sort_dir)

    def _query(
        self,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]:
        matched = [e for e in self._events if _matches(e, filters)]
        matched.sort(key=lambda e: _sort_key(e, sort_by), reverse=(sort_dir == "desc"))
        total = len(matched)
        start = (page - 1) * page_size
        return matched[start : start + page_size], total
