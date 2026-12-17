import json
import logging

import httpx

from trading_shared.audit import (
    AuditEventDraft,
    AuditRecorder,
    HttpAuditRecorder,
    NoOpAuditRecorder,
)
from trading_shared.context import (
    client_ip_var,
    request_id_var,
    user_agent_var,
)
from trading_shared.logging import configure_logging


async def test_noop_audit_recorder_implements_protocol():
    recorder: AuditRecorder = NoOpAuditRecorder()
    await recorder.record(
        AuditEventDraft(
            action="auth.sign_in",
            service="auth",
            resource_type="session",
            outcome="success",
            user_id="usr-1",
        )
    )


async def test_http_audit_recorder_sends_service_key_request_id_and_redacted_metadata():
    captured: list[tuple[httpx.Request, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(201, json={"success": True, "data": {}})

    recorder = HttpAuditRecorder(
        "http://audit.test",
        "audit-secret-key-01234567890123456789",
        transport=httpx.MockTransport(handler),
    )
    assert recorder._timeout == 1.5

    rid = request_id_var.set("req-audit-1")
    ip = client_ip_var.set("203.0.113.10")
    ua = user_agent_var.set("X" * 300)
    try:
        await recorder.record(
            AuditEventDraft(
                action="mt5_bridge.token_created",
                service="mt5-bridge",
                resource_type="ingest_token",
                resource_id="tok-1",
                outcome="success",
                actor_role="user",
                user_id="usr-1",
                metadata={"token_id": "tok-1", "ingest_token": "plaintext-leak"},
            )
        )
    finally:
        user_agent_var.reset(ua)
        client_ip_var.reset(ip)
        request_id_var.reset(rid)

    assert len(captured) == 1
    req, body = captured[0]
    assert req.url.path == "/api/v1/audit/events"
    assert req.headers["x-service-key"] == "audit-secret-key-01234567890123456789"
    assert req.headers["x-request-id"] == "req-audit-1"
    assert body["request_id"] == "req-audit-1"
    assert body["client_ip"] == "203.0.113.10"
    assert len(body["user_agent"]) == 256
    assert body["metadata"]["token_id"] == "tok-1"
    assert body["metadata"]["ingest_token"] == "[REDACTED]"


async def test_http_audit_recorder_never_raises_and_logs_sanitized_fallback(capsys):
    configure_logging("INFO", service_name="execution")

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("audit timed out", request=request)

    recorder = HttpAuditRecorder(
        "http://audit.test",
        "audit-secret-key-01234567890123456789",
        transport=httpx.MockTransport(failing_handler),
    )

    rid = request_id_var.set("req-halt-99")
    try:
        await recorder.record(
            AuditEventDraft(
                action="execution.halt",
                service="execution",
                resource_type="kill_switch",
                resource_id="usr-1",
                outcome="success",
                actor_role="trader",
                user_id="usr-1",
                metadata={"reason": "emergency", "secret": "should-be-redacted"},
            )
        )
    finally:
        request_id_var.reset(rid)

    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    err_logs = [e for e in lines if e["level"] == "ERROR"]
    assert len(err_logs) == 1
    entry = err_logs[0]
    assert entry["request_id"] == "req-halt-99"
    assert entry["audit_fallback"]["action"] == "execution.halt"
    assert entry["audit_fallback"]["metadata"]["secret"] == "[REDACTED]"
    assert "should-be-redacted" not in json.dumps(entry)
    assert "audit-secret-key" not in json.dumps(entry)
    logging.getLogger().handlers.clear()
