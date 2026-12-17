"""Cross-service acceptance tests for Spec 009: logging, tracing, redaction, and audit."""

from __future__ import annotations

import json
import logging

from tests.acceptance_services.harness import (
    ANALYTICS,
    AUDIT,
    AUTH,
    BRIDGE,
    PASSWORD,
    SERVICE_KEY,
    Stack,
)
from trading_shared.logging import configure_logging


async def test_request_id_propagates_across_services_and_errors_and_logs_json(
    stack: Stack, capsys
) -> None:
    user = await stack.register()
    configure_logging("INFO", service_name="acceptance")
    capsys.readouterr()

    # 1. analytics -> journal cross-service call propagates X-Request-ID and binds user_id
    res = await stack.analytics.get(
        f"{ANALYTICS}/summary",
        headers={**user.headers, "X-Request-ID": "trace-cross-001"},
    )
    assert res.status_code == 200
    assert res.headers["X-Request-ID"] == "trace-cross-001"

    out = capsys.readouterr().out
    records = [json.loads(line) for line in out.strip().splitlines()]
    access_logs = [
        r
        for r in records
        if r.get("logger") == "trading_shared.access" and r.get("request_id") == "trace-cross-001"
    ]
    paths = {r["path"] for r in access_logs}
    assert "/api/v1/analytics/summary" in paths
    assert "/api/v1/journal/dataset" in paths
    assert all(r["user_id"] == user.user_id for r in access_logs)

    # 2. Domain / app error renders ErrorResponse with request_id matching X-Request-ID header
    err = await stack.audit.get(
        f"{AUDIT}/events/00000000-0000-4000-8000-000000000099",
        headers={**user.headers, "X-Request-ID": "trace-err-404"},
    )
    assert err.status_code == 404
    assert err.headers["X-Request-ID"] == "trace-err-404"
    body = err.json()
    assert body["success"] is False
    assert body["error"]["code"] == "AUDIT_EVENT_NOT_FOUND"
    assert body["request_id"] == "trace-err-404"

    # 3. Malformed X-Request-ID is replaced with safe UUID hex
    bad = await stack.analytics.get(
        f"{ANALYTICS}/summary",
        headers={**user.headers, "X-Request-ID": "bad\nheader"},
    )
    assert bad.status_code == 200
    assert len(bad.headers["X-Request-ID"]) == 32
    assert bad.headers["X-Request-ID"] != "bad\nheader"
    logging.getLogger().handlers.clear()


async def test_mt5_bridge_ingest_token_binds_user_id_and_logs_redact_secrets(
    stack: Stack, capsys
) -> None:
    user = await stack.register()
    configure_logging("INFO", service_name="mt5-bridge")
    capsys.readouterr()

    tok_res = await stack.bridge.post(
        f"{BRIDGE}/tokens",
        json={"name": "Observability EA"},
        headers={**user.headers, "X-Request-ID": "req-tok-1"},
    )
    assert tok_res.status_code == 201
    plaintext_token = tok_res.json()["data"]["plaintext_token"]

    # EA heartbeat + empty deals ingest using EA ingest token
    hb = await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            "account_login": 999111,
            "server": "Broker-Demo",
            "broker": "Demo",
            "currency": "USD",
            "balance": "1000.00",
            "equity": "1000.00",
        },
        headers={"Authorization": f"Bearer {plaintext_token}", "X-Request-ID": "req-ea-hb-1"},
    )
    assert hb.status_code == 200
    assert hb.headers["X-Request-ID"] == "req-ea-hb-1"

    raw_stdout = capsys.readouterr().out
    assert plaintext_token not in raw_stdout
    assert SERVICE_KEY not in raw_stdout
    assert PASSWORD not in raw_stdout
    records = [json.loads(line) for line in raw_stdout.strip().splitlines()]
    hb_log = next(
        r
        for r in records
        if r.get("logger") == "trading_shared.access" and r.get("request_id") == "req-ea-hb-1"
    )
    assert hb_log["user_id"] == user.user_id
    logging.getLogger().handlers.clear()


async def test_audit_trail_end_to_end_multi_tenant_and_admin(stack: Stack) -> None:
    # Failed sign-in on unknown email emits unresolved audit event with email_hmac
    unknown_email = "nobody-unknown@acceptance-tests.com"
    fail_res = await stack.auth.post(
        f"{AUTH}/sign-in",
        json={"email": unknown_email, "password": "WrongPassword123!"},
        headers={"X-Request-ID": "req-fail-login-1"},
    )
    assert fail_res.status_code == 401

    user_a = await stack.register()
    user_b = await stack.register()
    admin = await stack.register(admin=True)

    # User A creates and revokes a bridge token, refreshes session, signs out
    tok_res = await stack.bridge.post(
        f"{BRIDGE}/tokens",
        json={"name": "Audit Token"},
        headers={**user_a.headers, "X-Request-ID": "req-create-tok-a"},
    )
    assert tok_res.status_code == 201
    token_id = tok_res.json()["data"]["token"]["id"]

    rev_res = await stack.bridge.delete(
        f"{BRIDGE}/tokens/{token_id}",
        headers={**user_a.headers, "X-Request-ID": "req-revoke-tok-a"},
    )
    assert rev_res.status_code == 200

    ref_res = await stack.auth.post(
        f"{AUTH}/refresh",
        json={"refresh_token": user_a.refresh_token},
        headers={"X-Request-ID": "req-refresh-a"},
    )
    assert ref_res.status_code == 200
    new_refresh = ref_res.json()["data"]["refresh_token"]

    out_res = await stack.auth.post(
        f"{AUTH}/sign-out",
        json={"refresh_token": new_refresh},
        headers={**user_a.headers, "X-Request-ID": "req-signout-a"},
    )
    assert out_res.status_code == 200

    # User A queries own timeline -> sees only own actions
    tl_a = await stack.audit.get(f"{AUDIT}/events", headers=user_a.headers)
    assert tl_a.status_code == 200
    items_a = tl_a.json()["data"]["items"]
    assert all(item["user_id"] == user_a.user_id for item in items_a)
    actions_a = {item["action"] for item in items_a}
    assert {
        "auth.sign_in",
        "auth.refresh",
        "auth.sign_out",
        "mt5_bridge.token_created",
        "mt5_bridge.token_revoked",
    }.issubset(actions_a)

    # Cross-tenant GET by event_id returns 404
    event_a_id = items_a[0]["event_id"]
    cross = await stack.audit.get(f"{AUDIT}/events/{event_a_id}", headers=user_b.headers)
    assert cross.status_code == 404
    assert cross.json()["error"]["code"] == "AUDIT_EVENT_NOT_FOUND"

    # Non-admin cannot access admin endpoint
    forbidden = await stack.audit.get(f"{AUDIT}/admin/events", headers=user_a.headers)
    assert forbidden.status_code == 403

    # Admin can query unresolved failed login by request_id and sees no raw unknown email
    admin_res = await stack.audit.get(
        f"{AUDIT}/admin/events?request_id=req-fail-login-1",
        headers=admin.headers,
    )
    assert admin_res.status_code == 200
    admin_items = admin_res.json()["data"]["items"]
    assert len(admin_items) == 1
    assert admin_items[0]["action"] == "auth.sign_in_failed"
    assert admin_items[0]["user_id"] is None
    assert "email_hmac" in admin_items[0]["metadata"]
    assert unknown_email not in json.dumps(admin_items[0])

    # Append-only: PUT, PATCH, DELETE do not exist
    for method in ("PUT", "PATCH", "DELETE"):
        mut = await stack.audit.request(
            method, f"{AUDIT}/events/{event_a_id}", headers=admin.headers
        )
        assert mut.status_code in (404, 405)
