"""Core strategy entities, causal market view, and order intent value objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal


class OrderAction(StrEnum):
    OPEN_MARKET = "OPEN_MARKET"
    CLOSE_POSITION = "CLOSE_POSITION"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class Bar:
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    spread_points: int = 0

    def __post_init__(self) -> None:
        if self.time.tzinfo is None or self.time.utcoffset() is None:
            raise ValueError("Bar.time must be timezone-aware")


@dataclass(frozen=True)
class OpenPositionView:
    ticket: int
    symbol: str
    side: Side
    volume_lots: Decimal
    open_price: Decimal
    sl: Decimal | None = None
    tp: Decimal | None = None


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    symbol: str
    action: OrderAction
    side: Side
    volume_lots: Decimal
    sl: Decimal | None = None
    tp: Decimal | None = None
    position_ticket: int | None = None
    reduce_only: bool = False
    reason: str = ""
    context: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CausalSignal:
    """Single-bar causal signal emitted by a strategy without lookahead."""

    bar_index: int
    time: datetime
    desired_side: Side | None  # BUY -> close shorts & open long; SELL -> close longs & open short
    volume_lots: Decimal
    sl_distance: Decimal | None
    tp_distance: Decimal | None
    reason: str = ""
    context: dict[str, str] = field(default_factory=dict)
    exit_long: bool = False
    exit_short: bool = False


class CausalMarketView:
    """Read-only view strictly capped at ``[:end_idx + 1]`` to prevent lookahead."""

    def __init__(self, bars: list[Bar], end_idx: int) -> None:
        if not bars:
            raise ValueError("bars must not be empty")
        if end_idx < 0 or end_idx >= len(bars):
            raise IndexError(f"end_idx {end_idx} out of range for {len(bars)} bars")
        self._visible = tuple(bars[: end_idx + 1])

    def __len__(self) -> int:
        return len(self._visible)

    @property
    def current(self) -> Bar:
        return self._visible[-1]

    def at(self, index: int) -> Bar:
        if index < 0 or index >= len(self._visible):
            raise IndexError(f"bar index {index} out of causal range [0, {len(self._visible) - 1}]")
        return self._visible[index]

    def bars(self, lookback: int | None = None) -> list[Bar]:
        if lookback is None or lookback >= len(self._visible):
            return list(self._visible)
        if lookback <= 0:
            return []
        return list(self._visible[-lookback:])

    def closes(self, lookback: int | None = None) -> list[Decimal]:
        return [b.close for b in self.bars(lookback)]


@dataclass(frozen=True)
class StrategyTemplate:
    key: str
    name: str
    description: str
    default_params: dict[str, Any]
    param_schema: dict[str, Any]
    supported_timeframes: tuple[str, ...]
    market_regime: str = "trend"
    recommended_risk_config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StrategyVersion:
    id: str
    user_id: str
    strategy_id: str
    version_number: int
    template_key: str | None
    params: dict[str, Any]
    causality_mode: Literal["closed_bar"]
    notes: str | None
    created_at: datetime
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None
    kind: Literal["template", "custom_dsl"] = "template"
    definition: dict[str, Any] | None = None
    definition_sha256: str | None = None
    warmup_bars: int = 0
    last_rigor_run_id: str | None = None


@dataclass(frozen=True)
class UserStrategy:
    id: str
    user_id: str
    name: str
    template_key: str | None
    description: str | None
    active_version: int
    created_at: datetime
    updated_at: datetime
    kind: Literal["template", "custom_dsl"] = "template"
    blueprint_key: str | None = None
    active_version_id: str | None = None
    is_favorite: bool = False
    is_locked: bool = False
    locked_at: datetime | None = None
    locked_reason: str | None = None
