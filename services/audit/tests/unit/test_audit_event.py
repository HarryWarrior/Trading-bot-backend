import uuid
from datetime import UTC, datetime

import pytest

from audit_service.domain.audit_event import AuditEvent
from audit_service.domain.errors import InvalidAuditEvent


def test_create_audit_event_generates_uuid4_and_truncates_user_agent():
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    event = AuditEvent.create(
        user_id="usr-1",
        actor_role="user",
        service="auth",
        action="auth.sign_in",
        resource_type="session",
        resource_id="sess-1",
        outcome="success",
        request_id="req-123",
        client_ip="192.0.2.10",
        user_agent="Mozilla/" + "x" * 300,
        metadata={"session_id": "sess-1"},
        created_at=now,
    )

    parsed = uuid.UUID(event.event_id)
    assert parsed.version == 4
    assert len(event.user_agent) == 256
    assert event.created_at == now


def test_create_audit_event_rejects_blank_action_or_bad_role():
    with pytest.raises(InvalidAuditEvent):
        AuditEvent.create(
            user_id="usr-1",
            actor_role="user",
            service="auth",
            action="   ",
            resource_type="session",
            outcome="success",
        )

    with pytest.raises(InvalidAuditEvent):
        AuditEvent.create(
            user_id="usr-1",
            actor_role="superuser",  # type: ignore[arg-type]
            service="auth",
            action="auth.sign_in",
            resource_type="session",
            outcome="success",
        )
