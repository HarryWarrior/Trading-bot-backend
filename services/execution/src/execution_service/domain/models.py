"""Execution domain value objects for market context, broker accounts, and intents."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class BarData:
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    spread_points: int = 0


@dataclass(frozen=True)
class QuoteData:
    symbol: str
    bid: Decimal
    ask: Decimal
    point: Decimal
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal
    tick_time: datetime


@dataclass(frozen=True)
class MarketFeedContext:
    bars: list[BarData]
    quote: QuoteData | None


@dataclass(frozen=True)
class StrategyIntent:
    intent_id: str
    symbol: str
    action: str
    side: str
    volume_lots: Decimal
    sl: Decimal | None
    tp: Decimal | None
    position_ticket: int | None
    reduce_only: bool
    reason: str


@dataclass(frozen=True)
class AccountInfo:
    account_ref: str
    trade_mode: str | None
    margin_mode: str | None
    balance: Decimal
    equity: Decimal
    status: str


@dataclass(frozen=True)
class BrokerPlacementResult:
    command_id: str
    broker_command_id: str
    position_ticket: int | None
    deal_ticket: int | None
    fill_price: Decimal | None
    retcode: int | None = None
    message: str = ""
    status: str = "PENDING"
    extra: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PendingCommandRef:
    command_id: str
    broker_command_id: str
    symbol: str
    side: str
    volume_lots: Decimal
    sl: Decimal | None = None
    tp: Decimal | None = None
