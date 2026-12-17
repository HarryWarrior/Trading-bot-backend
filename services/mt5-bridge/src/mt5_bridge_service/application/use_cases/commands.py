from datetime import datetime
from decimal import Decimal

from mt5_bridge_service.application.ports.accounts import AccountRepository
from mt5_bridge_service.application.ports.clock import Clock
from mt5_bridge_service.application.ports.commands import CommandRepository
from mt5_bridge_service.application.ports.ids import IdGenerator
from mt5_bridge_service.domain.account import BrokerAccount, account_ref
from mt5_bridge_service.domain.command import (
    DEFAULT_COMMAND_TTL_SECONDS,
    DEFAULT_LEASE_SECONDS,
    BrokerCommand,
    CommandAck,
    CommandAction,
    CommandStatus,
)
from mt5_bridge_service.domain.errors import AccountNotFound, CommandNotFound


class EnqueueCommand:
    def __init__(self, commands: CommandRepository, clock: Clock, ids: IdGenerator) -> None:
        self._commands = commands
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        *,
        user_id: str,
        account_ref_str: str,
        command_id: str,
        deployment_id: str,
        action: CommandAction,
        symbol: str,
        side: str | None = None,
        volume_lots: Decimal | None = None,
        sl: Decimal | None = None,
        tp: Decimal | None = None,
        position_ticket: int | None = None,
        magic: int = 3001,
        comment: str = "",
        timeframe: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        ttl_seconds: int = DEFAULT_COMMAND_TTL_SECONDS,
    ) -> tuple[BrokerCommand, bool]:
        cmd = BrokerCommand.create(
            id=self._ids.new_id(),
            user_id=user_id,
            account_ref=account_ref_str,
            command_id=command_id,
            deployment_id=deployment_id,
            action=action,
            symbol=symbol,
            side=side,
            volume_lots=volume_lots,
            sl=sl,
            tp=tp,
            position_ticket=position_ticket,
            magic=magic,
            comment=comment,
            timeframe=timeframe,
            start_time=start_time,
            end_time=end_time,
            now=self._clock.now(),
            ttl_seconds=ttl_seconds,
        )
        return await self._commands.enqueue_idempotent(cmd)


class LeaseNextCommand:
    def __init__(self, commands: CommandRepository, clock: Clock) -> None:
        self._commands = commands
        self._clock = clock

    async def execute(
        self,
        user_id: str,
        account_login: int,
        server: str,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> BrokerCommand | None:
        ref = account_ref(account_login, server.strip())
        return await self._commands.lease_next(user_id, ref, self._clock.now(), lease_seconds)


class AckCommand:
    def __init__(self, commands: CommandRepository, clock: Clock) -> None:
        self._commands = commands
        self._clock = clock

    async def execute(self, user_id: str, command_ref: str, ack: CommandAck) -> BrokerCommand:
        return await self._commands.ack_command(user_id, command_ref, ack, self._clock.now())


class GetCommand:
    def __init__(self, commands: CommandRepository) -> None:
        self._commands = commands

    async def execute(self, user_id: str, command_ref: str) -> BrokerCommand:
        cmd = await self._commands.get(user_id, command_ref)
        if cmd is None:
            raise CommandNotFound(command_ref)
        return cmd


class ListCommands:
    def __init__(self, commands: CommandRepository) -> None:
        self._commands = commands

    async def execute(
        self,
        user_id: str,
        *,
        account_ref_str: str | None = None,
        deployment_id: str | None = None,
        status: CommandStatus | None = None,
        limit: int = 100,
    ) -> list[BrokerCommand]:
        return await self._commands.list_for_user(
            user_id,
            account_ref=account_ref_str,
            deployment_id=deployment_id,
            status=status,
            limit=max(1, min(limit, 500)),
        )


class GetAccount:
    def __init__(self, accounts: AccountRepository) -> None:
        self._accounts = accounts

    async def execute(self, user_id: str, account_ref_str: str) -> BrokerAccount:
        account = await self._accounts.get_account(user_id, account_ref_str)
        if account is None:
            raise AccountNotFound(account_ref_str)
        return account


class SetLiveArmed:
    def __init__(self, accounts: AccountRepository) -> None:
        self._accounts = accounts

    async def execute(self, user_id: str, account_ref_str: str, armed: bool) -> BrokerAccount:
        account = await self._accounts.set_live_armed(user_id, account_ref_str, armed)
        if account is None:
            raise AccountNotFound(account_ref_str)
        return account
