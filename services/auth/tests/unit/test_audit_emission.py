import hashlib
import hmac

import pytest

from auth_service.application.use_cases.promote_to_admin import PromoteToAdmin, UserNotFound
from auth_service.application.use_cases.refresh_session import RefreshSession
from auth_service.application.use_cases.reset_password import ResetPassword
from auth_service.application.use_cases.sign_in import SignIn
from auth_service.application.use_cases.sign_out import SignOut
from auth_service.domain.errors import EmailNotVerified, InvalidCredentials, InvalidToken
from trading_shared.audit import AuditEventDraft


class SpyAuditRecorder:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


async def test_auth_use_cases_emit_expected_audit_events(world):
    audit = SpyAuditRecorder()
    hmac_key = "test-hmac-secret-key-012345678901"

    # 1. Unknown email sign-in failed -> email_hmac, never raw email
    sign_in = SignIn(
        world.users,
        world.sessions,
        world.hasher,
        world.issuer,
        world.secrets,
        world.clock,
        audit=audit,
        email_hmac_key=hmac_key,
    )
    with pytest.raises(InvalidCredentials):
        await sign_in.execute("Stranger@Mail.com", "BadPass123!")

    ev = audit.events[-1]
    assert ev.action == "auth.sign_in_failed"
    assert ev.outcome == "failure"
    assert ev.user_id is None
    assert ev.metadata["reason_code"] == "INVALID_CREDENTIALS"
    expected_hmac = hmac.new(hmac_key.encode(), b"stranger@mail.com", hashlib.sha256).hexdigest()
    assert ev.metadata["email_hmac"] == expected_hmac
    assert "stranger" not in str(ev.metadata).lower()

    # 2. Unverified sign-in -> denied
    user = await world.sign_up().execute("trader@mail.com", "Secret123!", "Trader")
    with pytest.raises(EmailNotVerified):
        await sign_in.execute("trader@mail.com", "Secret123!")
    assert audit.events[-1].action == "auth.sign_in_failed"
    assert audit.events[-1].outcome == "denied"
    assert audit.events[-1].user_id == user.id
    assert audit.events[-1].metadata["reason_code"] == "EMAIL_UNVERIFIED"

    # 3. Verified sign-in -> success
    await world.verify().execute("trader@mail.com", world.email.verifications[-1][1])
    tokens = await sign_in.execute("trader@mail.com", "Secret123!")
    assert audit.events[-1].action == "auth.sign_in"
    assert audit.events[-1].outcome == "success"
    assert audit.events[-1].user_id == user.id
    assert "session_id" in audit.events[-1].metadata

    # 4. Refresh -> success and failure
    refresh = RefreshSession(
        world.users, world.sessions, world.issuer, world.secrets, world.clock, audit=audit
    )
    rotated = await refresh.execute(tokens.refresh_token)
    assert audit.events[-1].action == "auth.refresh"
    assert audit.events[-1].outcome == "success"
    assert audit.events[-1].user_id == user.id

    with pytest.raises(InvalidToken):
        await refresh.execute("nonexistent-refresh")
    assert audit.events[-1].action == "auth.refresh"
    assert audit.events[-1].outcome == "failure"

    # 5. Sign out -> success
    sign_out = SignOut(world.sessions, audit=audit)
    await sign_out.execute(rotated.refresh_token, user_id=user.id, actor_role=user.role.value)
    assert audit.events[-1].action == "auth.sign_out"
    assert audit.events[-1].outcome == "success"
    assert audit.events[-1].user_id == user.id

    # 6. Password reset -> success and failure
    await world.forgot().execute("trader@mail.com")
    reset_token = world.email.resets[-1][1]
    reset = ResetPassword(
        world.users, world.resets, world.sessions, world.hasher, world.clock, audit=audit
    )
    await reset.execute(reset_token, "NewSecret123!")
    assert audit.events[-1].action == "auth.password_reset"
    assert audit.events[-1].outcome == "success"
    assert audit.events[-1].user_id == user.id
    assert "sessions_revoked_count" in audit.events[-1].metadata

    with pytest.raises(InvalidToken):
        await reset.execute("bad-reset-token", "NewSecret123!")
    assert audit.events[-1].action == "auth.password_reset"
    assert audit.events[-1].outcome == "failure"

    # 7. Role promotion -> success and denied
    promote = PromoteToAdmin(world.users, audit=audit)
    await promote.execute("trader@mail.com", promoted_by="ops-admin")
    assert audit.events[-1].action == "auth.role_promoted"
    assert audit.events[-1].outcome == "success"
    assert audit.events[-1].metadata["old_role"] == "user"
    assert audit.events[-1].metadata["new_role"] == "admin"

    with pytest.raises(UserNotFound):
        await promote.execute("missing@mail.com")
    assert audit.events[-1].action == "auth.role_promoted"
    assert audit.events[-1].outcome == "denied"
