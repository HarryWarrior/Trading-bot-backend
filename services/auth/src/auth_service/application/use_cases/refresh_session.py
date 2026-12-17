from datetime import timedelta

from auth_service.application.ports.clock import Clock
from auth_service.application.ports.repositories import SessionRepository, UserRepository
from auth_service.application.ports.security import AccessTokenIssuer, SecretGenerator
from auth_service.application.use_cases.session_issue import open_session
from auth_service.domain.errors import InvalidToken
from auth_service.domain.tokens import REFRESH_TOKEN_TTL, AuthTokens, digest
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class RefreshSession:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        issuer: AccessTokenIssuer,
        secrets: SecretGenerator,
        clock: Clock,
        refresh_ttl: timedelta = REFRESH_TOKEN_TTL,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._issuer = issuer
        self._secrets = secrets
        self._clock = clock
        self._refresh_ttl = refresh_ttl
        self._audit = audit or NoOpAuditRecorder()

    async def execute(self, refresh_token: str) -> AuthTokens:
        """Rotate a refresh token: the presented one is consumed and a new pair is issued.

        Raises:
            InvalidToken: If the token is unknown, expired, revoked or already used.
        """
        user_id = await self._sessions.consume(digest(refresh_token), self._clock.now())
        user = await self._users.get_by_id(user_id) if user_id else None
        if user is None:
            await self._audit.record(
                AuditEventDraft(
                    action="auth.refresh",
                    service="auth",
                    resource_type="session",
                    outcome="failure",
                    actor_role="system",
                    user_id=user_id,
                    metadata={"reason_code": "INVALID_TOKEN"},
                )
            )
            raise InvalidToken("Invalid or expired refresh token.")
        tokens = await open_session(
            user, self._sessions, self._issuer, self._secrets, self._clock, self._refresh_ttl
        )
        session_id = digest(tokens.refresh_token)[:16]
        await self._audit.record(
            AuditEventDraft(
                action="auth.refresh",
                service="auth",
                resource_type="session",
                resource_id=session_id,
                outcome="success",
                actor_role=user.role.value,
                user_id=user.id,
                metadata={"session_id": session_id},
            )
        )
        return tokens
