from mt5_bridge_service.application.use_cases.issue_token import IssueIngestToken
from mt5_bridge_service.application.use_cases.revoke_token import RevokeIngestToken
from trading_shared.audit import AuditEventDraft


class SpyAuditRecorder:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


async def test_issue_and_revoke_token_emit_audit_without_plaintext(tokens, clock, ids):
    audit = SpyAuditRecorder()

    token, plaintext = await IssueIngestToken(tokens, clock, ids, audit=audit).execute(
        "usr-1", "Main EA"
    )
    assert len(audit.events) == 1
    created = audit.events[0]
    assert created.action == "mt5_bridge.token_created"
    assert created.service == "mt5-bridge"
    assert created.resource_type == "ingest_token"
    assert created.resource_id == token.id
    assert created.user_id == "usr-1"
    assert created.outcome == "success"
    assert created.metadata["token_id"] == token.id
    assert created.metadata["label"] == "Main EA"
    assert plaintext not in str(created.metadata)
    assert token.hash not in str(created.metadata)

    await RevokeIngestToken(tokens, clock, audit=audit).execute("usr-1", token.id)
    assert len(audit.events) == 2
    revoked = audit.events[1]
    assert revoked.action == "mt5_bridge.token_revoked"
    assert revoked.resource_id == token.id
    assert revoked.metadata["token_id"] == token.id
    assert revoked.metadata["label"] == "Main EA"
