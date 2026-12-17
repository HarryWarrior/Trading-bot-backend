"""Composition root: the only place that knows which adapter implements which port."""

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from mt5_bridge_service.adapters.outbound.journal_gateway import JournalHttpGateway
from mt5_bridge_service.adapters.outbound.mongo_accounts import MongoAccountRepository
from mt5_bridge_service.adapters.outbound.mongo_commands import MongoCommandRepository
from mt5_bridge_service.adapters.outbound.mongo_markets import MongoMarketRepository
from mt5_bridge_service.adapters.outbound.mongo_tokens import MongoTokenRepository
from mt5_bridge_service.adapters.outbound.system_clock import SystemClock
from mt5_bridge_service.adapters.outbound.uuid_ids import UuidIdGenerator
from mt5_bridge_service.application.ports.accounts import AccountRepository
from mt5_bridge_service.application.ports.clock import Clock
from mt5_bridge_service.application.ports.commands import CommandRepository
from mt5_bridge_service.application.ports.ids import IdGenerator
from mt5_bridge_service.application.ports.journal import JournalGateway
from mt5_bridge_service.application.ports.markets import MarketRepository
from mt5_bridge_service.application.ports.tokens import TokenRepository
from mt5_bridge_service.application.use_cases.authenticate_token import AuthenticateIngestToken
from mt5_bridge_service.application.use_cases.commands import (
    AckCommand,
    EnqueueCommand,
    GetAccount,
    GetCommand,
    LeaseNextCommand,
    ListCommands,
    SetLiveArmed,
)
from mt5_bridge_service.application.use_cases.ingest_deals import IngestDeals
from mt5_bridge_service.application.use_cases.ingest_market import IngestMarket
from mt5_bridge_service.application.use_cases.ingest_positions import IngestPositions
from mt5_bridge_service.application.use_cases.issue_token import IssueIngestToken
from mt5_bridge_service.application.use_cases.list_accounts import ListAccounts
from mt5_bridge_service.application.use_cases.list_market import (
    ListCandles,
    ListCandleSymbols,
    ListPositions,
    ListQuotes,
)
from mt5_bridge_service.application.use_cases.list_tokens import ListIngestTokens
from mt5_bridge_service.application.use_cases.record_heartbeat import RecordHeartbeat
from mt5_bridge_service.application.use_cases.revoke_token import RevokeIngestToken
from mt5_bridge_service.settings import BridgeSettings
from trading_shared.audit import AuditRecorder, build_audit_recorder
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: BridgeSettings
    mongo_client: AsyncIOMotorClient | None
    tokens: TokenRepository
    accounts: AccountRepository
    markets: MarketRepository
    commands: CommandRepository
    issue_token: IssueIngestToken
    revoke_token: RevokeIngestToken
    list_tokens: ListIngestTokens
    authenticate_token: AuthenticateIngestToken
    record_heartbeat: RecordHeartbeat
    list_accounts: ListAccounts
    get_account: GetAccount
    set_live_armed: SetLiveArmed
    ingest_deals: IngestDeals
    ingest_market: IngestMarket
    list_candles: ListCandles
    list_candle_symbols: ListCandleSymbols
    list_quotes: ListQuotes
    ingest_positions: IngestPositions
    list_positions: ListPositions
    enqueue_command: EnqueueCommand
    lease_next_command: LeaseNextCommand
    ack_command: AckCommand
    get_command: GetCommand
    list_commands: ListCommands

    async def create_indexes(self) -> None:
        # In-memory test doubles have no indexes to build.
        for repository in (self.tokens, self.accounts, self.markets, self.commands):
            create = getattr(repository, "create_indexes", None)
            if create is not None:
                await create()

    def close(self) -> None:
        if self.mongo_client is not None:
            self.mongo_client.close()


def build_container(
    settings: BridgeSettings,
    journal: JournalGateway | None = None,
    tokens: TokenRepository | None = None,
    accounts: AccountRepository | None = None,
    clock: Clock | None = None,
    markets: MarketRepository | None = None,
    commands: CommandRepository | None = None,
    ids: IdGenerator | None = None,
    audit: AuditRecorder | None = None,
) -> Container:
    client = None
    if tokens is None or accounts is None or markets is None or commands is None:
        client = create_mongo_client(settings.mongodb_url)
        db = client[settings.database_name]
        tokens = tokens or MongoTokenRepository(db)
        accounts = accounts or MongoAccountRepository(db)
        markets = markets or MongoMarketRepository(db)
        commands = commands or MongoCommandRepository(db)
    journal = journal or JournalHttpGateway(
        settings.journal_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.journal_timeout_seconds,
    )
    clock = clock or SystemClock()
    ids = ids or UuidIdGenerator()
    recorder = audit or build_audit_recorder(
        settings.audit_url,
        settings.audit_service_key.get_secret_value() if settings.audit_service_key else None,
    )
    return Container(
        settings=settings,
        mongo_client=client,
        tokens=tokens,
        accounts=accounts,
        markets=markets,
        commands=commands,
        issue_token=IssueIngestToken(tokens, clock, ids, audit=recorder),
        revoke_token=RevokeIngestToken(tokens, clock, audit=recorder),
        list_tokens=ListIngestTokens(tokens),
        authenticate_token=AuthenticateIngestToken(tokens, clock),
        record_heartbeat=RecordHeartbeat(accounts, clock, commands),
        list_accounts=ListAccounts(accounts, clock),
        get_account=GetAccount(accounts),
        set_live_armed=SetLiveArmed(accounts),
        ingest_deals=IngestDeals(journal, accounts),
        ingest_market=IngestMarket(markets, accounts, clock),
        list_candles=ListCandles(markets),
        list_candle_symbols=ListCandleSymbols(markets),
        list_quotes=ListQuotes(markets),
        ingest_positions=IngestPositions(markets, clock),
        list_positions=ListPositions(markets),
        enqueue_command=EnqueueCommand(commands, clock, ids),
        lease_next_command=LeaseNextCommand(commands, clock),
        ack_command=AckCommand(commands, clock),
        get_command=GetCommand(commands),
        list_commands=ListCommands(commands),
    )
