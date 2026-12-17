from auth_service.application.ports.clock import Clock
from auth_service.application.ports.repositories import (
    PasswordResetRepository,
    SessionRepository,
    UserRepository,
)
from auth_service.application.ports.security import PasswordHasher
from auth_service.domain.errors import InvalidToken
from auth_service.domain.tokens import digest
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class ResetPassword:
    def __init__(
        self,
        users: UserRepository,
        resets: PasswordResetRepository,
        sessions: SessionRepository,
        hasher: PasswordHasher,
        clock: Clock,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._users = users
        self._resets = resets
        self._sessions = sessions
        self._hasher = hasher
        self._clock = clock
        self._audit = audit or NoOpAuditRecorder()

    async def execute(self, token: str, new_password: str) -> None:
        """Set a new password with a single-use token and revoke every session of the user.

        Raises:
            InvalidToken: If the token is unknown, expired or already used.
        """
        user_id = await self._resets.consume(digest(token), self._clock.now())
        if user_id is None:
            await self._audit.record(
                AuditEventDraft(
                    action="auth.password_reset",
                    service="auth",
                    resource_type="user",
                    outcome="failure",
                    actor_role="system",
                    metadata={"reason_code": "INVALID_TOKEN"},
                )
            )
            raise InvalidToken("Invalid or expired reset token.")
        await self._users.set_password_hash(user_id, self._hasher.hash(new_password))
        await self._resets.revoke_all(user_id)
        revoked = await self._sessions.revoke_all(user_id)
        revoked_count = revoked if isinstance(revoked, int) else 0
        await self._audit.record(
            AuditEventDraft(
                action="auth.password_reset",
                service="auth",
                resource_type="user",
                resource_id=user_id,
                outcome="success",
                actor_role="user",
                user_id=user_id,
                metadata={"sessions_revoked_count": revoked_count},
            )
        )
