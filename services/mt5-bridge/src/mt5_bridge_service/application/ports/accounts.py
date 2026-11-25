from datetime import datetime
from typing import Protocol

from mt5_bridge_service.domain.account import BrokerAccount


class AccountRepository(Protocol):
    async def upsert_heartbeat(self, account: BrokerAccount) -> BrokerAccount:
        """Upsert by ``(user_id, account_ref)`` and return the stored account.

        Heartbeat fields are overwritten; ``last_deal_at`` and ``live_armed`` are kept as stored.
        """
        ...

    async def get_account(self, user_id: str, account_ref: str) -> BrokerAccount | None:
        """Return one account belonging to ``user_id``, or ``None``."""
        ...

    async def list_for_user(self, user_id: str) -> list[BrokerAccount]:
        """Ordered by ``account_ref``."""
        ...

    async def touch_last_deal(self, user_id: str, account_ref: str, at: datetime) -> None:
        """Raise ``last_deal_at`` to ``at`` (never lowers it)."""
        ...

    async def set_live_armed(
        self, user_id: str, account_ref: str, armed: bool
    ) -> BrokerAccount | None:
        """Toggle the 2-second command polling arming flag for ``(user_id, account_ref)``."""
        ...
