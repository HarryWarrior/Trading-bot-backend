from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

from audit_service.adapters.outbound.memory_audit_repository import InMemoryAuditRepository
from audit_service.main import create_app
from audit_service.settings import AuditSettings

JWT_SECRET = "audit-test-jwt-secret-key-01234567890123456789"
SERVICE_KEY = "audit-test-service-key-01234567890123456789"


def _jwt(user_id: str, role: str = "user") -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": user_id,
            "email": f"{user_id}@test.com",
            "role": role,
            "iat": now,
            "exp": now + timedelta(minutes=15),
        },
        JWT_SECRET,
        algorithm="HS256",
    )


@pytest.fixture
def client() -> TestClient:
    settings = AuditSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=JWT_SECRET,
        audit_service_key=SERVICE_KEY,
    )
    app = create_app(settings, repository=InMemoryAuditRepository())
    return TestClient(app)


def test_post_requires_valid_service_key_fail_closed(client):
    payload = {
        "user_id": "user-a",
        "actor_role": "user",
        "service": "auth",
        "action": "auth.sign_in",
        "resource_type": "session",
        "outcome": "success",
    }
    no_key = client.post("/api/v1/audit/events", json=payload)
    assert no_key.status_code == 403
    assert no_key.json()["error"]["code"] == "FORBIDDEN"

    wrong_key = client.post(
        "/api/v1/audit/events",
        json=payload,
        headers={"X-Service-Key": "wrong-key"},
    )
    assert wrong_key.status_code == 403


def test_ingest_user_timeline_cross_tenant_404_and_admin_query(client):
    res_a = client.post(
        "/api/v1/audit/events",
        json={
            "user_id": "user-a",
            "actor_role": "user",
            "service": "auth",
            "action": "auth.sign_in",
            "resource_type": "session",
            "resource_id": "sess-1",
            "outcome": "success",
            "user_agent": "UA-" + "a" * 300,
            "metadata": {"session_id": "sess-1"},
        },
        headers={"X-Service-Key": SERVICE_KEY, "X-Request-ID": "req-ingest-1"},
    )
    assert res_a.status_code == 201
    event_a = res_a.json()["data"]
    assert event_a["request_id"] == "req-ingest-1"
    assert event_a["created_at"].endswith("Z")
    assert len(event_a["user_agent"]) == 256

    client.post(
        "/api/v1/audit/events",
        json={
            "user_id": "user-b",
            "actor_role": "trader",
            "service": "execution",
            "action": "execution.halt",
            "resource_type": "kill_switch",
            "outcome": "success",
        },
        headers={"X-Service-Key": SERVICE_KEY, "X-Request-ID": "req-ingest-2"},
    )

    # User A sees only User A's events
    list_a = client.get(
        "/api/v1/audit/events",
        headers={"Authorization": f"Bearer {_jwt('user-a')}"},
    )
    assert list_a.status_code == 200
    assert list_a.json()["data"]["pagination"]["total_items"] == 1
    assert list_a.json()["data"]["items"][0]["event_id"] == event_a["event_id"]

    # User B gets 404 on User A's event_id
    cross_get = client.get(
        f"/api/v1/audit/events/{event_a['event_id']}",
        headers={"Authorization": f"Bearer {_jwt('user-b')}"},
    )
    assert cross_get.status_code == 404
    assert cross_get.json()["error"]["code"] == "AUDIT_EVENT_NOT_FOUND"

    # Non-admin gets 403 on admin endpoint
    non_admin = client.get(
        "/api/v1/audit/admin/events",
        headers={"Authorization": f"Bearer {_jwt('user-a', role='user')}"},
    )
    assert non_admin.status_code == 403

    # Admin can filter across tenants
    admin_res = client.get(
        "/api/v1/audit/admin/events?service=execution&action=execution.halt",
        headers={"Authorization": f"Bearer {_jwt('admin-1', role='admin')}"},
    )
    assert admin_res.status_code == 200
    assert admin_res.json()["data"]["pagination"]["total_items"] == 1
    assert admin_res.json()["data"]["items"][0]["user_id"] == "user-b"


def test_no_put_patch_or_delete_routes_exist(client):
    event_id = "00000000-0000-4000-8000-000000000001"
    for method in ("PUT", "PATCH", "DELETE"):
        resp = client.request(method, f"/api/v1/audit/events/{event_id}")
        assert resp.status_code in (404, 405)


def test_date_range_filters_and_ingest_redacts_metadata(client):
    t1 = "2026-12-17T10:00:00Z"
    t2 = "2026-12-17T14:00:00Z"
    res1 = client.post(
        "/api/v1/audit/events",
        json={
            "user_id": "user-a",
            "actor_role": "user",
            "service": "auth",
            "action": "auth.sign_in",
            "resource_type": "session",
            "outcome": "success",
            "metadata": {"password": "raw", "session_id": "s1"},
            "created_at": t1,
        },
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert res1.status_code == 201
    assert res1.json()["data"]["metadata"]["password"] == "[REDACTED]"

    res2 = client.post(
        "/api/v1/audit/events",
        json={
            "user_id": "user-a",
            "actor_role": "user",
            "service": "auth",
            "action": "auth.sign_out",
            "resource_type": "session",
            "outcome": "success",
            "created_at": t2,
        },
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert res2.status_code == 201

    filtered = client.get(
        "/api/v1/audit/events",
        params={"from": "2026-12-17T12:00:00Z", "to": "2026-12-17T15:00:00Z"},
        headers={"Authorization": f"Bearer {_jwt('user-a')}"},
    )
    assert filtered.status_code == 200
    items = filtered.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["action"] == "auth.sign_out"


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "healthy", "service": "audit"}
