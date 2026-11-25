from datetime import datetime
from typing import Protocol

from mt5_bridge_service.domain.command import BrokerCommand, CommandAck, CommandStatus


class CommandRepository(Protocol):
    async def enqueue_idempotent(self, command: BrokerCommand) -> tuple[BrokerCommand, bool]:
        """Insert command if ``(user_id, command_id)`` is unseen; return ``(cmd, created)``."""
        ...

    async def get(self, user_id: str, command_ref: str) -> BrokerCommand | None:
        """Lookup by ``id`` or ``command_id`` scoped to ``user_id``."""
        ...

    async def list_for_user(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        deployment_id: str | None = None,
        status: CommandStatus | None = None,
        limit: int = 100,
    ) -> list[BrokerCommand]:
        """List commands for ``user_id``, newest first."""
        ...

    async def lease_next(
        self,
        user_id: str,
        account_ref: str,
        now: datetime,
        lease_seconds: int,
    ) -> BrokerCommand | None:
        """Expire stale commands and atomically lease the oldest pending command."""
        ...

    async def ack_command(
        self,
        user_id: str,
        command_ref: str,
        ack: CommandAck,
        now: datetime,
    ) -> BrokerCommand:
        """Apply EA acknowledgement and transition status atomically."""
        ...

    async def has_active_commands(self, user_id: str, account_ref: str, now: datetime) -> bool:
        """True if at least one non-expired PENDING or LEASED command exists."""
        ...
