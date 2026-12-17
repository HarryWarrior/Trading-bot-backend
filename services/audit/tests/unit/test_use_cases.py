from datetime import UTC, datetime, timedelta

import pytest

from audit_service.adapters.outbound.memory_audit_repository import InMemoryAuditRepository
from audit_service.application.ports.audit_repository import AuditQueryFilters
from audit_service.application.use_cases.admin_list_audit_events import AdminListAuditEvents
from audit_service.application.use_cases.get_audit_event import GetAuditEvent
from audit_service.application.use_cases.list_user_audit_events import ListUserAuditEvents
from audit_service.application.use_cases.record_audit_event import RecordAuditEvent
from audit_service.domain.errors import AuditEventNotFound
from trading_shared.envelope import PageParams


async def test_user_timeline_isolated_by_user_id_and_cross_tenant_get_raises_404():
    repo = InMemoryAuditRepository()
    recorder = RecordAuditEvent(repo)
    e_a = await recorder.execute(
        user_id="user-a",
        actor_role="user",
        service="auth",
        action="auth.sign_in",
        resource_type="session",
        outcome="success",
        request_id="req-a",
    )
    await recorder.execute(
        user_id="user-b",
        actor_role="user",
        service="mt5-bridge",
        action="mt5_bridge.token_created",
        resource_type="ingest_token",
        outcome="success",
        request_id="req-b",
    )

    items, total = await ListUserAuditEvents(repo).execute(
        "user-a", AuditQueryFilters(), PageParams()
    )
    assert total == 1
    assert [i.event_id for i in items] == [e_a.event_id]

    own = await GetAuditEvent(repo).execute("user-a", e_a.event_id)
    assert own.event_id == e_a.event_id

    with pytest.raises(AuditEventNotFound):
        await GetAuditEvent(repo).execute("user-b", e_a.event_id)


async def test_admin_list_filters_across_users_and_dates():
    repo = InMemoryAuditRepository()
    recorder = RecordAuditEvent(repo)
    t0 = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=2)

    await recorder.execute(
        user_id="user-a",
        actor_role="user",
        service="auth",
        action="auth.sign_in",
        resource_type="session",
        outcome="success",
        request_id="req-1",
        created_at=t0,
    )
    e2 = await recorder.execute(
        user_id=None,
        actor_role="system",
        service="auth",
        action="auth.sign_in_failed",
        resource_type="session",
        outcome="failure",
        request_id="req-2",
        created_at=t1,
    )

    items, total = await AdminListAuditEvents(repo).execute(
        AuditQueryFilters(
            request_id="req-2",
            action="auth.sign_in_failed",
            outcome="failure",
            date_from=t0 + timedelta(hours=1),
        ),
        PageParams(),
    )
    assert total == 1
    assert items[0].event_id == e2.event_id
