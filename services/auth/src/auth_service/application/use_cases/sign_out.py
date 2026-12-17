from auth_service.application.ports.repositories import SessionRepository
from auth_service.domain.tokens import digest
from trading_shared.audit import AuditActorRole, AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class SignOut:
    def __init__(self, sessions: SessionRepository, *, audit: AuditRecorder | None = None) -> None:
        self._sessions = sessions
        self._audit = audit or NoOpAuditRecorder()

    async def execute(
        self,
        refresh_token: str,
        *,
        user_id: str | None = None,
        actor_role: AuditActorRole = "user",
    ) -> None:
        """Revoke the session of the refresh token. Idempotent."""
        token_hash = digest(refresh_token)
        await self._sessions.revoke(token_hash)
        session_id = token_hash[:16]
        await self._audit.record(
            AuditEventDraft(
                action="auth.sign_out",
                service="auth",
                resource_type="session",
                resource_id=session_id,
                outcome="success",
                actor_role=actor_role,
                user_id=user_id,
                metadata={"session_id": session_id},
            )
        )
