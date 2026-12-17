"""List paginated audit events strictly scoped to the authenticated user."""

from audit_service.application.ports.audit_repository import AuditQueryFilters, AuditRepository
from audit_service.domain.audit_event import AuditEvent
from trading_shared.envelope import PageParams


class ListUserAuditEvents:
    def __init__(self, repository: AuditRepository) -> None:
        self._repository = repository

    async def execute(
        self, user_id: str, filters: AuditQueryFilters, params: PageParams
    ) -> tuple[list[AuditEvent], int]:
        return await self._repository.list_by_user(
            user_id,
            AuditQueryFilters(
                user_id=user_id,
                request_id=filters.request_id,
                action=filters.action,
                service=filters.service,
                outcome=filters.outcome,
                date_from=filters.date_from,
                date_to=filters.date_to,
                q=params.q or filters.q,
            ),
            params.page,
            params.page_size,
            params.sort_by,
            params.sort_dir,
        )
