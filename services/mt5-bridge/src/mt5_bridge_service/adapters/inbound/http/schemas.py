"""Request/response models of the bridge API (HTTP edge only)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from mt5_bridge_service.application.ports.journal import IngestDealsResult
from mt5_bridge_service.application.use_cases.ingest_market import (
    MAX_CANDLES_PER_REQUEST,
    MAX_QUOTES_PER_REQUEST,
    IngestMarketResult,
    RawCandleInput,
    RawQuoteInput,
)
from mt5_bridge_service.application.use_cases.ingest_positions import (
    MAX_POSITIONS_PER_SNAPSHOT,
    RawPositionInput,
)
from mt5_bridge_service.application.use_cases.list_accounts import AccountOverview
from mt5_bridge_service.domain.account import BrokerAccount, Heartbeat
from mt5_bridge_service.domain.command import (
    DEFAULT_COMMAND_TTL_SECONDS,
    MAX_COMMAND_TTL_SECONDS,
    BrokerCommand,
    CommandAck,
    CommandAction,
    CommandStatus,
)
from mt5_bridge_service.domain.deal import MAX_DEALS_PER_REQUEST, RawDeal
from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot
from mt5_bridge_service.domain.token import MAX_NAME_LENGTH, IngestToken

_CENT = Decimal("0.01")
# MT5 DEAL_TYPE_BUY / DEAL_TYPE_SELL: the only deal types that move a position.
_TRADE_DEAL_TYPES = (0, 1)


def money(value: Decimal) -> float:
    return float(value.quantize(_CENT, rounding=ROUND_HALF_UP))


def _opt_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


# --- EA-facing ------------------------------------------------------------------------------


class DealIn(BaseModel):
    """One raw MT5 deal; ``time`` must carry its offset (the EA sends UTC with ``Z``)."""

    ticket: int = Field(ge=0)
    position_id: int = Field(ge=0)
    time: AwareDatetime
    type: int = Field(ge=0)
    entry: int = Field(ge=0)
    symbol: str = Field(default="", max_length=64)
    volume: Decimal = Decimal(0)
    price: Decimal = Decimal(0)
    commission: Decimal = Decimal(0)
    swap: Decimal = Decimal(0)
    fee: Decimal = Decimal(0)
    profit: Decimal = Decimal(0)
    sl: Decimal | None = None
    tp: Decimal | None = None
    comment: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def _trade_deals_need_volume(self) -> DealIn:
        # Same rule as journal: rejected here so the EA gets a 422 instead of a forwarded batch.
        if self.type in _TRADE_DEAL_TYPES and self.volume <= 0:
            raise ValueError("BUY/SELL deals need a volume greater than 0")
        return self

    def to_domain(self) -> RawDeal:
        return RawDeal(
            ticket=self.ticket,
            position_id=self.position_id,
            time=self.time.astimezone(UTC),
            type=self.type,
            entry=self.entry,
            symbol=self.symbol,
            volume=self.volume,
            price=self.price,
            commission=self.commission,
            swap=self.swap,
            profit=self.profit,
            sl=self.sl,
            tp=self.tp,
            comment=self.comment,
            fee=self.fee,
        )


class IngestDealsIn(BaseModel):
    account_login: int = Field(gt=0)
    server: str = Field(min_length=1, max_length=128)
    deals: list[DealIn] = Field(default_factory=list, max_length=MAX_DEALS_PER_REQUEST)


class SkippedPositionOut(BaseModel):
    position_id: str
    reason: str


class IngestDealsOut(BaseModel):
    received: int
    new: int
    trades_upserted: int
    balance_events: int = 0
    skipped: list[SkippedPositionOut] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, result: IngestDealsResult) -> IngestDealsOut:
        return cls(
            received=result.received,
            new=result.new,
            trades_upserted=result.trades_upserted,
            balance_events=result.balance_events,
            skipped=[
                SkippedPositionOut(position_id=s.position_id, reason=s.reason)
                for s in result.skipped
            ],
        )


class HeartbeatIn(BaseModel):
    account_login: int = Field(gt=0)
    server: str = Field(min_length=1, max_length=128)
    balance: Decimal
    equity: Decimal
    terminal_build: int | None = Field(default=None, ge=0)
    trade_mode: Literal["demo", "contest", "real"] | None = None
    margin_mode: Literal["hedging", "netting"] | None = None
    broker_timezone: str | None = Field(default=None, max_length=64)
    order_execution_enabled: bool = True
    allow_real_execution: bool = False

    def to_domain(self) -> Heartbeat:
        return Heartbeat(
            login=self.account_login,
            server=self.server,
            balance=self.balance,
            equity=self.equity,
            terminal_build=self.terminal_build,
            trade_mode=self.trade_mode,
            margin_mode=self.margin_mode,
            broker_timezone=self.broker_timezone,
            order_execution_enabled=self.order_execution_enabled,
            allow_real_execution=self.allow_real_execution,
        )


class MarketCandleIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=64)
    timeframe: str = Field(min_length=2, max_length=16)
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    tick_volume: int = Field(default=0, ge=0)
    spread_points: int = Field(default=0, ge=0)

    def to_input(self) -> RawCandleInput:
        return RawCandleInput(
            symbol=self.symbol,
            timeframe=self.timeframe,
            time=self.time,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            tick_volume=self.tick_volume,
            spread_points=self.spread_points,
        )


class QuoteIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=64)
    bid: Decimal = Field(gt=0)
    ask: Decimal = Field(gt=0)
    spread_points: int = Field(default=0, ge=0)
    point: Decimal = Field(gt=0)
    contract_size: Decimal = Field(gt=0)
    tick_size: Decimal | None = Field(default=None, gt=0)
    tick_value: Decimal | None = Field(default=None, gt=0)
    volume_min: Decimal = Field(gt=0)
    volume_step: Decimal = Field(gt=0)
    volume_max: Decimal = Field(gt=0)
    stops_level: int = Field(default=0, ge=0)
    freeze_level: int = Field(default=0, ge=0)
    market_open: bool = True
    tick_time: datetime

    def to_input(self) -> RawQuoteInput:
        return RawQuoteInput(
            symbol=self.symbol,
            bid=self.bid,
            ask=self.ask,
            spread_points=self.spread_points,
            point=self.point,
            contract_size=self.contract_size,
            volume_min=self.volume_min,
            volume_step=self.volume_step,
            volume_max=self.volume_max,
            tick_time=self.tick_time,
            tick_size=self.tick_size,
            tick_value=self.tick_value,
            stops_level=self.stops_level,
            freeze_level=self.freeze_level,
            market_open=self.market_open,
        )


class IngestMarketIn(BaseModel):
    account_login: int = Field(gt=0)
    server: str = Field(min_length=1, max_length=128)
    candles: list[MarketCandleIn] = Field(default_factory=list, max_length=MAX_CANDLES_PER_REQUEST)
    quotes: list[QuoteIn] = Field(default_factory=list, max_length=MAX_QUOTES_PER_REQUEST)


class IngestMarketOut(BaseModel):
    candles_upserted: int
    quotes_upserted: int

    @classmethod
    def from_domain(cls, result: IngestMarketResult) -> IngestMarketOut:
        return cls(
            candles_upserted=result.candles_upserted,
            quotes_upserted=result.quotes_upserted,
        )


class OpenPositionIn(BaseModel):
    ticket: int = Field(gt=0)
    symbol: str = Field(min_length=1, max_length=64)
    side: Literal["BUY", "SELL"]
    volume_lots: Decimal = Field(gt=0)
    open_price: Decimal = Field(gt=0)
    sl: Decimal | None = None
    tp: Decimal | None = None
    profit: Decimal = Decimal(0)
    magic: int = 3001
    comment: str = Field(default="", max_length=128)
    opened_at: AwareDatetime

    def to_input(self) -> RawPositionInput:
        return RawPositionInput(
            ticket=self.ticket,
            symbol=self.symbol,
            side=self.side,
            volume_lots=self.volume_lots,
            open_price=self.open_price,
            sl=self.sl,
            tp=self.tp,
            profit=self.profit,
            magic=self.magic,
            comment=self.comment,
            opened_at=self.opened_at,
        )


class IngestPositionsIn(BaseModel):
    account_login: int = Field(gt=0)
    server: str = Field(min_length=1, max_length=128)
    positions: list[OpenPositionIn] = Field(
        default_factory=list, max_length=MAX_POSITIONS_PER_SNAPSHOT
    )


class IngestPositionsOut(BaseModel):
    account_ref: str
    positions_count: int


class CommandAckIn(BaseModel):
    outcome: Literal["done", "rejected", "ambiguous"]
    retcode: int | None = None
    message: str = Field(default="", max_length=256)
    deal_ticket: int | None = Field(default=None, ge=0)
    position_ticket: int | None = Field(default=None, ge=0)
    fill_price: Decimal | None = None

    def to_domain(self) -> CommandAck:
        return CommandAck(
            outcome=self.outcome,
            retcode=self.retcode,
            message=self.message,
            deal_ticket=self.deal_ticket,
            position_ticket=self.position_ticket,
            fill_price=self.fill_price,
        )


# --- user-facing & internal -----------------------------------------------------------------


class CreateTokenIn(BaseModel):
    name: str = Field(max_length=MAX_NAME_LENGTH * 2)


class TokenOut(BaseModel):
    """A token as listed: never the hash, never the plaintext."""

    id: str
    name: str
    scope: str
    active: bool
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None

    @classmethod
    def from_domain(cls, token: IngestToken) -> TokenOut:
        return cls(
            id=token.id,
            name=token.name,
            scope=token.scope,
            active=token.is_active,
            created_at=token.created_at,
            last_used_at=token.last_used_at,
            revoked_at=token.revoked_at,
        )


class CreatedTokenOut(BaseModel):
    """The only response that ever contains the plaintext token."""

    token: TokenOut
    plaintext_token: str


class TokenEnvelope(BaseModel):
    token: TokenOut


class AccountOut(BaseModel):
    account_ref: str
    login: int
    server: str
    balance: float
    equity: float
    terminal_build: int | None
    trade_mode: str | None = None
    margin_mode: str | None = None
    broker_timezone: str | None = None
    live_armed: bool = False
    order_execution_enabled: bool = True
    allow_real_execution: bool = False
    last_heartbeat: datetime | None
    last_deal_at: datetime | None
    status: str

    @classmethod
    def from_domain(cls, account: BrokerAccount, status: str) -> AccountOut:
        return cls(
            account_ref=account.account_ref,
            login=account.login,
            server=account.server,
            balance=money(account.balance),
            equity=money(account.equity),
            terminal_build=account.terminal_build,
            trade_mode=account.trade_mode,
            margin_mode=account.margin_mode,
            broker_timezone=account.broker_timezone,
            live_armed=account.live_armed,
            order_execution_enabled=account.order_execution_enabled,
            allow_real_execution=account.allow_real_execution,
            last_heartbeat=account.last_heartbeat,
            last_deal_at=account.last_deal_at,
            status=status,
        )

    @classmethod
    def from_overview(cls, overview: AccountOverview) -> AccountOut:
        return cls.from_domain(overview.account, overview.status.value)


class AccountEnvelope(BaseModel):
    account: AccountOut
    command_poll_interval_seconds: int = 60


class AccountListOut(BaseModel):
    items: list[AccountOut]


class ArmAccountIn(BaseModel):
    armed: bool


class MarketCandleOut(BaseModel):
    account_ref: str
    symbol: str
    timeframe: str
    time: datetime
    open: float
    high: float
    low: float
    close: float
    tick_volume: int
    spread_points: int

    @classmethod
    def from_domain(cls, c: MarketCandle) -> MarketCandleOut:
        return cls(
            account_ref=c.account_ref,
            symbol=c.symbol,
            timeframe=c.timeframe,
            time=c.time,
            open=float(c.open),
            high=float(c.high),
            low=float(c.low),
            close=float(c.close),
            tick_volume=c.tick_volume,
            spread_points=c.spread_points,
        )


class QuoteOut(BaseModel):
    account_ref: str
    symbol: str
    bid: float
    ask: float
    spread_points: int
    point: float
    contract_size: float
    tick_size: float | None = None
    tick_value: float | None = None
    volume_min: float
    volume_step: float
    volume_max: float
    stops_level: int = 0
    freeze_level: int = 0
    market_open: bool = True
    tick_time: datetime
    received_at: datetime

    @classmethod
    def from_domain(cls, q: QuoteSnapshot) -> QuoteOut:
        return cls(
            account_ref=q.account_ref,
            symbol=q.symbol,
            bid=float(q.bid),
            ask=float(q.ask),
            spread_points=q.spread_points,
            point=float(q.point),
            contract_size=float(q.contract_size),
            tick_size=_opt_float(q.tick_size),
            tick_value=_opt_float(q.tick_value),
            volume_min=float(q.volume_min),
            volume_step=float(q.volume_step),
            volume_max=float(q.volume_max),
            stops_level=q.stops_level,
            freeze_level=q.freeze_level,
            market_open=q.market_open,
            tick_time=q.tick_time,
            received_at=q.received_at,
        )


class AccountSymbolOut(BaseModel):
    symbol: str
    bid: float
    ask: float
    spread_points: int
    point: float
    contract_size: float
    tick_size: float | None
    tick_value: float | None
    volume_min: float
    volume_step: float
    volume_max: float
    stops_level: int
    freeze_level: int
    market_open: bool
    tick_time: datetime
    trade_mode: str | None = None

    @classmethod
    def from_domain(cls, q: QuoteSnapshot, trade_mode: str | None) -> AccountSymbolOut:
        return cls(
            symbol=q.symbol,
            bid=float(q.bid),
            ask=float(q.ask),
            spread_points=q.spread_points,
            point=float(q.point),
            contract_size=float(q.contract_size),
            tick_size=_opt_float(q.tick_size),
            tick_value=_opt_float(q.tick_value),
            volume_min=float(q.volume_min),
            volume_step=float(q.volume_step),
            volume_max=float(q.volume_max),
            stops_level=q.stops_level,
            freeze_level=q.freeze_level,
            market_open=q.market_open,
            tick_time=q.tick_time,
            trade_mode=trade_mode,
        )


class AccountSymbolsOut(BaseModel):
    account_ref: str
    trade_mode: str | None
    items: list[AccountSymbolOut]


class OpenPositionOut(BaseModel):
    account_ref: str
    ticket: int
    symbol: str
    side: str
    volume_lots: float
    open_price: float
    sl: float | None
    tp: float | None
    profit: float
    magic: int
    comment: str
    opened_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(cls, p: OpenPositionSnapshot) -> OpenPositionOut:
        return cls(
            account_ref=p.account_ref,
            ticket=p.ticket,
            symbol=p.symbol,
            side=p.side,
            volume_lots=float(p.volume_lots),
            open_price=float(p.open_price),
            sl=_opt_float(p.sl),
            tp=_opt_float(p.tp),
            profit=money(p.profit),
            magic=p.magic,
            comment=p.comment,
            opened_at=p.opened_at,
            updated_at=p.updated_at,
        )


class EnqueueCommandIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    account_ref: str = Field(min_length=3, max_length=128)
    command_id: str = Field(min_length=1, max_length=128)
    deployment_id: str = Field(min_length=1, max_length=128)
    action: CommandAction
    symbol: str = Field(default="", max_length=64)
    side: Literal["BUY", "SELL"] | None = None
    volume_lots: Decimal | None = Field(default=None, gt=0)
    sl: Decimal | None = None
    tp: Decimal | None = None
    position_ticket: int | None = Field(default=None, gt=0)
    magic: int = 3001
    comment: str = Field(default="", max_length=64)
    timeframe: str | None = Field(default=None, max_length=16)
    start_time: AwareDatetime | None = None
    end_time: AwareDatetime | None = None
    ttl_seconds: int = Field(default=DEFAULT_COMMAND_TTL_SECONDS, gt=0, le=MAX_COMMAND_TTL_SECONDS)


class BrokerCommandOut(BaseModel):
    id: str
    user_id: str
    account_ref: str
    command_id: str
    deployment_id: str
    action: str
    symbol: str
    side: str | None
    volume_lots: float | None
    sl: float | None
    tp: float | None
    position_ticket: int | None
    magic: int
    comment: str
    timeframe: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    status: str
    retcode: int | None
    retcode_class: str | None
    message: str
    deal_ticket: int | None
    fill_price: float | None
    created_at: datetime | None
    updated_at: datetime | None
    lease_expires_at: datetime | None
    expires_at: datetime | None

    @classmethod
    def from_domain(cls, cmd: BrokerCommand) -> BrokerCommandOut:
        return cls(
            id=cmd.id,
            user_id=cmd.user_id,
            account_ref=cmd.account_ref,
            command_id=cmd.command_id,
            deployment_id=cmd.deployment_id,
            action=cmd.action.value,
            symbol=cmd.symbol,
            side=cmd.side,
            volume_lots=_opt_float(cmd.volume_lots),
            sl=_opt_float(cmd.sl),
            tp=_opt_float(cmd.tp),
            position_ticket=cmd.position_ticket,
            magic=cmd.magic,
            comment=cmd.comment,
            timeframe=cmd.timeframe,
            start_time=cmd.start_time.astimezone(UTC) if cmd.start_time is not None else None,
            end_time=cmd.end_time.astimezone(UTC) if cmd.end_time is not None else None,
            status=cmd.status.value,
            retcode=cmd.retcode,
            retcode_class=cmd.retcode_class.value if cmd.retcode_class else None,
            message=cmd.message,
            deal_ticket=cmd.deal_ticket,
            fill_price=_opt_float(cmd.fill_price),
            created_at=cmd.created_at,
            updated_at=cmd.updated_at,
            lease_expires_at=cmd.lease_expires_at,
            expires_at=cmd.expires_at,
        )


class CommandEnvelope(BaseModel):
    command: BrokerCommandOut
    created: bool | None = None


class NextCommandEnvelope(BaseModel):
    command: BrokerCommandOut | None
    poll_interval_seconds: int


class CandleListOut(BaseModel):
    items: list[MarketCandleOut]


class CandleSymbolOut(BaseModel):
    symbol: str
    timeframe: str
    count: int
    first_time: datetime | None
    last_time: datetime | None


class CandleSymbolListOut(BaseModel):
    items: list[CandleSymbolOut]


class QuoteListOut(BaseModel):
    items: list[QuoteOut]


class PositionListOut(BaseModel):
    items: list[OpenPositionOut]


class CommandStatusFilter(BaseModel):
    status: CommandStatus | None = None
