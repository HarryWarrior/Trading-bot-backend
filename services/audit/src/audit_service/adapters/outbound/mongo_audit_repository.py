"""MongoDB append-only repository for ``audit_db.audit_events``."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel

from audit_service.application.ports.audit_repository import AuditQueryFilters
from audit_service.domain.audit_event import AuditEvent
from trading_shared.mongo import ensure_indexes

COLLECTION_NAME = "audit_events"
ALLOWED_SORT_FIELDS = frozenset({"created_at", "action", "service", "outcome"})


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _build_query(filters: AuditQueryFilters) -> dict[str, Any]:
    query: dict[str, Any] = {}
    if filters.user_id is not None:
        query["user_id"] = filters.user_id
    if filters.request_id is not None:
        query["request_id"] = filters.request_id
    if filters.action is not None:
        query["action"] = filters.action
    if filters.service is not None:
        query["service"] = filters.service
    if filters.outcome is not None:
        query["outcome"] = filters.outcome
    if filters.date_from is not None or filters.date_to is not None:
        time_filter: dict[str, Any] = {}
        if filters.date_from is not None:
            time_filter["$gte"] = _utc(filters.date_from)
        if filters.date_to is not None:
            time_filter["$lte"] = _utc(filters.date_to)
        query["created_at"] = time_filter
    if filters.q and filters.q.strip():
        pattern = re.escape(filters.q.strip())
        query["$or"] = [
            {"action": {"$regex": pattern, "$options": "i"}},
            {"service": {"$regex": pattern, "$options": "i"}},
            {"resource_type": {"$regex": pattern, "$options": "i"}},
            {"resource_id": {"$regex": pattern, "$options": "i"}},
            {"request_id": {"$regex": pattern, "$options": "i"}},
        ]
    return query


class MongoAuditRepository:
    def __init__(self, db: AsyncIOMotorDatabase, retention_days: int = 365) -> None:
        self._col = db[COLLECTION_NAME]
        self._retention_days = retention_days

    async def ensure_indexes(self) -> None:
        ttl_seconds = max(1, self._retention_days) * 86400
        await ensure_indexes(
            self._col,
            [
                IndexModel([("event_id", ASCENDING)], unique=True, name="event_id_unique"),
                IndexModel(
                    [("user_id", ASCENDING), ("created_at", DESCENDING)],
                    name="user_id_created_at_desc",
                ),
                IndexModel([("request_id", ASCENDING)], name="request_id_idx"),
                IndexModel(
                    [("action", ASCENDING), ("created_at", DESCENDING)],
                    name="action_created_at_desc",
                ),
                IndexModel(
                    [("service", ASCENDING), ("created_at", DESCENDING)],
                    name="service_created_at_desc",
                ),
                IndexModel(
                    [("created_at", ASCENDING)],
                    expireAfterSeconds=ttl_seconds,
                    name="created_at_ttl",
                ),
            ],
        )

    async def create_indexes(self) -> None:
        await self.ensure_indexes()

    async def append(self, event: AuditEvent) -> None:
        doc = {
            "event_id": event.event_id,
            "user_id": event.user_id,
            "actor_role": event.actor_role,
            "service": event.service,
            "action": event.action,
            "resource_type": event.resource_type,
            "resource_id": event.resource_id,
            "outcome": event.outcome,
            "request_id": event.request_id,
            "client_ip": event.client_ip,
            "user_agent": event.user_agent,
            "metadata": dict(event.metadata),
            "created_at": event.created_at,
        }
        await self._col.insert_one(doc)

    async def get_by_id(self, user_id: str, event_id: str) -> AuditEvent | None:
        doc = await self._col.find_one({"user_id": user_id, "event_id": event_id})
        return None if doc is None else self._to_domain(doc)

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
        return await self._query(scoped, page, page_size, sort_by, sort_dir)

    async def list_admin(
        self,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]:
        return await self._query(filters, page, page_size, sort_by, sort_dir)

    async def _query(
        self,
        filters: AuditQueryFilters,
        page: int,
        page_size: int,
        sort_by: str | None,
        sort_dir: Literal["asc", "desc"],
    ) -> tuple[list[AuditEvent], int]:
        query = _build_query(filters)
        sort_field = sort_by if sort_by in ALLOWED_SORT_FIELDS else "created_at"
        direction = ASCENDING if sort_dir == "asc" else DESCENDING
        total = await self._col.count_documents(query)
        cursor = (
            self._col.find(query)
            .sort(sort_field, direction)
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        items = [self._to_domain(doc) async for doc in cursor]
        return items, total

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> AuditEvent:
        return AuditEvent(
            event_id=doc["event_id"],
            user_id=doc.get("user_id"),
            actor_role=doc["actor_role"],
            service=doc["service"],
            action=doc["action"],
            resource_type=doc["resource_type"],
            resource_id=doc.get("resource_id"),
            outcome=doc["outcome"],
            request_id=doc.get("request_id"),
            client_ip=doc.get("client_ip"),
            user_agent=doc.get("user_agent"),
            metadata=dict(doc.get("metadata") or {}),
            created_at=_utc(doc["created_at"]),
        )
