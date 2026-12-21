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
    contract_size: Decimal = Decimal("100000")
    tick_size: Decimal | None = None
    tick_value: Decimal | None = None
    pip_size: Decimal | None = None
    stops_level: int = 0
    freeze_level: int = 0
    market_open: bool = True
    spread_points: int | None = None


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
    order_execution_enabled: bool = True
    allow_real_execution: bool = False
    last_heartbeat_at: datetime | None = None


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
    action: str = "OPEN_MARKET"
    position_ticket: int | None = None


@dataclass(frozen=True)
class JournalTradeInfo:
    """Closed real MT5 trade returned by journal for PnL/R settlement."""

    position_id: str
    symbol: str
    side: str
    volume_lots: Decimal
    open_time: datetime
    close_time: datetime
    open_price: Decimal
    close_price: Decimal
    net_pnl_usd: Decimal
    commission: Decimal = Decimal("0")
    swap: Decimal = Decimal("0")
    stop_loss: Decimal | None = None
    source: str = "mt5"
