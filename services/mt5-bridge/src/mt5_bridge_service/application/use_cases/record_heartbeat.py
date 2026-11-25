from mt5_bridge_service.application.ports.accounts import AccountRepository
from mt5_bridge_service.application.ports.clock import Clock
from mt5_bridge_service.application.ports.commands import CommandRepository
from mt5_bridge_service.domain.account import BrokerAccount, Heartbeat

ARMED_POLL_INTERVAL_SECONDS = 2
IDLE_POLL_INTERVAL_SECONDS = 60


class RecordHeartbeat:
    def __init__(
        self,
        accounts: AccountRepository,
        clock: Clock,
        commands: CommandRepository | None = None,
    ) -> None:
        self._accounts = accounts
        self._clock = clock
        self._commands = commands

    async def execute(self, user_id: str, hb: Heartbeat) -> BrokerAccount:
        """Upsert the account ``login@server`` of ``user_id`` with the reported state.

        Raises:
            InvalidHeartbeat: If the heartbeat has no valid login/server.
        """
        account = BrokerAccount.from_heartbeat(user_id, hb, self._clock.now())
        return await self._accounts.upsert_heartbeat(account)

    async def poll_interval_seconds(self, user_id: str, account: BrokerAccount) -> int:
        if account.live_armed:
            return ARMED_POLL_INTERVAL_SECONDS
        if self._commands is not None and await self._commands.has_active_commands(
            user_id, account.account_ref, self._clock.now()
        ):
            return ARMED_POLL_INTERVAL_SECONDS
        return IDLE_POLL_INTERVAL_SECONDS
