from auth_service.application.ports.repositories import UserRepository
from auth_service.domain.errors import AuthError
from auth_service.domain.user import Role, normalize_email
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class UserNotFound(AuthError):
    code = "USER_NOT_FOUND"
    http_status = 404


class PromoteToAdmin:
    def __init__(self, users: UserRepository, *, audit: AuditRecorder | None = None) -> None:
        self._users = users
        self._audit = audit or NoOpAuditRecorder()

    async def execute(self, email: str, *, promoted_by: str = "cli") -> None:
        """Grant the admin role.

        Raises:
            UserNotFound: If no user has that (normalized) email.
        """
        user = await self._users.get_by_email(normalize_email(email))
        if user is None:
            await self._audit.record(
                AuditEventDraft(
                    action="auth.role_promoted",
                    service="auth",
                    resource_type="user",
                    outcome="denied",
                    actor_role="system",
                    metadata={"reason_code": "USER_NOT_FOUND", "promoted_by": promoted_by},
                )
            )
            raise UserNotFound("No user with that email.")
        old_role = user.role.value
        await self._users.set_role(user.id, Role.ADMIN)
        await self._audit.record(
            AuditEventDraft(
                action="auth.role_promoted",
                service="auth",
                resource_type="user",
                resource_id=user.id,
                outcome="success",
                actor_role="system" if promoted_by == "cli" else "admin",
                user_id=user.id,
                metadata={
                    "target_user_id": user.id,
                    "old_role": old_role,
                    "new_role": Role.ADMIN.value,
                    "promoted_by": promoted_by,
                },
            )
        )
