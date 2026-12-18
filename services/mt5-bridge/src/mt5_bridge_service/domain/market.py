"""Market candles, live quotes, and open broker position snapshots pushed by the EA."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal


def _require_utc(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware UTC")
    if value.utcoffset() != UTC.utcoffset(value):
        raise ValueError(f"{name} must be normalized to UTC")


@dataclass(frozen=True)
class MarketCandle:
    """Closed OHLCV bar streamed by the MT5 EA for backtesting and signal evaluation."""

    user_id: str
    account_ref: str
    symbol: str
    timeframe: str
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    tick_volume: int
    spread_points: int = 0

    def __post_init__(self) -> None:
        _require_utc(self.time, "time")
        if not self.symbol.strip() or not self.timeframe.strip():
            raise ValueError("symbol and timeframe must not be blank")
        if self.tick_volume < 0 or self.spread_points < 0:
            raise ValueError("tick_volume and spread_points must be non-negative")


@dataclass(frozen=True)
class QuoteSnapshot:
    """Latest symbol quote + MT5 SymbolInfo constraints pushed by the EA."""

    user_id: str
    account_ref: str
    symbol: str
    bid: Decimal
    ask: Decimal
    spread_points: int
    point: Decimal
    contract_size: Decimal
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal
    tick_time: datetime
    received_at: datetime
    tick_size: Decimal | None = None
    tick_value: Decimal | None = None
    stops_level: int = 0
    freeze_level: int = 0
    market_open: bool = True

    def __post_init__(self) -> None:
        _require_utc(self.tick_time, "tick_time")
        _require_utc(self.received_at, "received_at")
        if not self.symbol.strip():
            raise ValueError("symbol must not be blank")
        if self.bid <= 0 or self.ask <= 0 or self.point <= 0 or self.contract_size <= 0:
            raise ValueError("prices, point, and contract_size must be positive")
        if self.volume_min <= 0 or self.volume_step <= 0 or self.volume_max < self.volume_min:
            raise ValueError("invalid symbol volume constraints")


@dataclass(frozen=True)
class OpenPositionSnapshot:
    """Currently open position on the user's MT5 terminal (hedging ticket aware)."""

    user_id: str
    account_ref: str
    ticket: int
    symbol: str
    side: str
    volume_lots: Decimal
    open_price: Decimal
    sl: Decimal | None
    tp: Decimal | None
    profit: Decimal
    magic: int
    comment: str
    opened_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        _require_utc(self.opened_at, "opened_at")
        _require_utc(self.updated_at, "updated_at")
        if self.ticket <= 0:
            raise ValueError("ticket must be positive")
        if not self.symbol.strip():
            raise ValueError("symbol must not be blank")
        if self.side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        if self.volume_lots <= 0 or self.open_price <= 0:
            raise ValueError("volume_lots and open_price must be positive")
