import uuid
from datetime import UTC, datetime

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient

from audit_service.adapters.outbound.mongo_audit_repository import MongoAuditRepository
from audit_service.application.ports.audit_repository import AuditQueryFilters
from audit_service.domain.audit_event import AuditEvent

MONGO_URL = "mongodb://localhost:27017"


@pytest.fixture
async def mongo_repo():
    sync_client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=1000)
    try:
        sync_client.admin.command("ping")
    except Exception:
        sync_client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")

    db_name = f"test_audit_{uuid.uuid4().hex}"
    motor_client = AsyncIOMotorClient(MONGO_URL, tz_aware=True)
    repo = MongoAuditRepository(motor_client[db_name], retention_days=365)
    await repo.ensure_indexes()
    try:
        yield repo, motor_client[db_name]
    finally:
        motor_client.close()
        sync_client.drop_database(db_name)
        sync_client.close()


async def test_ensure_indexes_and_append_only_queries(mongo_repo):
    repo, db = mongo_repo
    indexes = await db["audit_events"].index_information()
    assert "event_id_unique" in indexes
    assert indexes["event_id_unique"]["unique"] is True
    assert "user_id_created_at_desc" in indexes
    assert "request_id_idx" in indexes
    assert "action_created_at_desc" in indexes
    assert "service_created_at_desc" in indexes
    assert indexes["created_at_ttl"]["expireAfterSeconds"] == 365 * 86400

    e1 = AuditEvent.create(
        user_id="user-1",
        actor_role="trader",
        service="execution",
        action="execution.halt",
        resource_type="kill_switch",
        resource_id="user-1",
        outcome="success",
        request_id="req-halt-1",
        metadata={"scope": "global", "reason": "test"},
        created_at=datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
    )
    e2 = AuditEvent.create(
        user_id="user-2",
        actor_role="user",
        service="auth",
        action="auth.sign_in",
        resource_type="session",
        outcome="success",
        request_id="req-other",
        created_at=datetime(2026, 12, 17, 13, 0, tzinfo=UTC),
    )
    await repo.append(e1)
    await repo.append(e2)

    assert await repo.get_by_id("user-1", e1.event_id) is not None
    assert await repo.get_by_id("user-2", e1.event_id) is None

    u1_items, u1_total = await repo.list_by_user("user-1", AuditQueryFilters(), 1, 20, None, "desc")
    assert u1_total == 1
    assert u1_items[0].event_id == e1.event_id

    admin_items, admin_total = await repo.list_admin(
        AuditQueryFilters(request_id="req-halt-1"), 1, 20, None, "desc"
    )
    assert admin_total == 1
    assert admin_items[0].action == "execution.halt"
