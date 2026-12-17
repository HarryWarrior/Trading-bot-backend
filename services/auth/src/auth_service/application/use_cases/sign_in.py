import hashlib
import hmac
from datetime import timedelta

from auth_service.application.ports.clock import Clock
from auth_service.application.ports.repositories import SessionRepository, UserRepository
from auth_service.application.ports.security import (
    AccessTokenIssuer,
    PasswordHasher,
    SecretGenerator,
)
from auth_service.application.use_cases.session_issue import open_session
from auth_service.domain.errors import EmailNotVerified, InvalidCredentials
from auth_service.domain.tokens import REFRESH_TOKEN_TTL, AuthTokens, digest
from auth_service.domain.user import normalize_email
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


def _email_hmac(email: str, key: str) -> str:
    normalized = normalize_email(email).encode("utf-8")
    if key:
        return hmac.new(key.encode("utf-8"), normalized, hashlib.sha256).hexdigest()
    return hashlib.sha256(normalized).hexdigest()


class SignIn:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        hasher: PasswordHasher,
        issuer: AccessTokenIssuer,
        secrets: SecretGenerator,
        clock: Clock,
        refresh_ttl: timedelta = REFRESH_TOKEN_TTL,
        *,
        audit: AuditRecorder | None = None,
        email_hmac_key: str = "",
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._hasher = hasher
        self._issuer = issuer
        self._secrets = secrets
        self._clock = clock
        self._refresh_ttl = refresh_ttl
        self._audit = audit or NoOpAuditRecorder()
        self._email_hmac_key = email_hmac_key

    async def execute(self, email: str, password: str) -> AuthTokens:
        """Authenticate and open a session.

        Raises:
            InvalidCredentials: Unknown email or wrong password (indistinguishable).
            EmailNotVerified: Correct credentials but the email is not verified yet.
        """
        user = await self._users.get_by_email(normalize_email(email))
        if user is None or not self._hasher.verify(password, user.password_hash):
            await self._audit.record(
                AuditEventDraft(
                    action="auth.sign_in_failed",
                    service="auth",
                    resource_type="session",
                    outcome="failure",
                    actor_role=user.role.value if user is not None else "system",
                    user_id=user.id if user is not None else None,
                    metadata={
                        "reason_code": "INVALID_CREDENTIALS",
                        "email_hmac": _email_hmac(email, self._email_hmac_key),
                    },
                )
            )
            raise InvalidCredentials("Invalid email or password.")
        if not user.email_verified:
            await self._audit.record(
                AuditEventDraft(
                    action="auth.sign_in_failed",
                    service="auth",
                    resource_type="session",
                    outcome="denied",
                    actor_role=user.role.value,
                    user_id=user.id,
                    metadata={
                        "reason_code": "EMAIL_UNVERIFIED",
                        "email_hmac": _email_hmac(email, self._email_hmac_key),
                    },
                )
            )
            raise EmailNotVerified("Email is not verified.")
        tokens = await open_session(
            user, self._sessions, self._issuer, self._secrets, self._clock, self._refresh_ttl
        )
        session_id = digest(tokens.refresh_token)[:16]
        await self._audit.record(
            AuditEventDraft(
                action="auth.sign_in",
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
