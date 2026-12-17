"""Composition root for the audit service."""

from __future__ import annotations

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from audit_service.adapters.outbound.mongo_audit_repository import MongoAuditRepository
from audit_service.application.ports.audit_repository import AuditRepository
from audit_service.application.use_cases.admin_list_audit_events import AdminListAuditEvents
from audit_service.application.use_cases.get_audit_event import GetAuditEvent
from audit_service.application.use_cases.list_user_audit_events import ListUserAuditEvents
from audit_service.application.use_cases.record_audit_event import RecordAuditEvent
from audit_service.settings import AuditSettings
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: AuditSettings
    mongo_client: AsyncIOMotorClient | None
    repository: AuditRepository
    record_event: RecordAuditEvent
    get_event: GetAuditEvent
    list_user_events: ListUserAuditEvents
    admin_list_events: AdminListAuditEvents

    async def ensure_indexes(self) -> None:
        ensure = getattr(self.repository, "ensure_indexes", None)
        if ensure is not None:
            await ensure()

    def close(self) -> None:
        if self.mongo_client is not None:
            self.mongo_client.close()


def build_container(
    settings: AuditSettings, repository: AuditRepository | None = None
) -> Container:
    client = None
    if repository is None:
        client = create_mongo_client(settings.mongodb_url)
        repository = MongoAuditRepository(
            client[settings.database_name],
            retention_days=settings.audit_retention_days,
        )
    return Container(
        settings=settings,
        mongo_client=client,
        repository=repository,
        record_event=RecordAuditEvent(repository),
        get_event=GetAuditEvent(repository),
        list_user_events=ListUserAuditEvents(repository),
        admin_list_events=AdminListAuditEvents(repository),
    )
