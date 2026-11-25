"""Backtester domain entities: causal bars, simulated trades, metrics, and runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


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
            raise ValueError("bar.time must be timezone-aware")
        if self.high < self.low:
            raise ValueError("bar.high must be >= bar.low")
        if self.open <= 0 or self.close <= 0 or self.low <= 0:
            raise ValueError("OHLC prices must be positive")


@dataclass(frozen=True)
class CausalSignal:
    """Signal computed at close of ``bar_index``; simulator fills at ``bar_index + 1`` open."""

    bar_index: int
    time: datetime
    desired_side: str | None
    volume_lots: Decimal
    sl_distance: Decimal | None = None
    tp_distance: Decimal | None = None
    reason: str = ""
    context: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SymbolSpec:
    point: Decimal
    contract_size: Decimal

    @classmethod
    def for_symbol(cls, symbol: str) -> SymbolSpec:
        upper = symbol.strip().upper()
        if "XAU" in upper or "GOLD" in upper:
            return cls(point=Decimal("0.01"), contract_size=Decimal("100"))
        if "JPY" in upper:
            return cls(point=Decimal("0.001"), contract_size=Decimal("100000"))
        return cls(point=Decimal("0.00001"), contract_size=Decimal("100000"))


@dataclass(frozen=True)
class BacktestConfig:
    symbol: str
    timeframe: str
    initial_balance: Decimal
    spread_points: int = 12
    slippage_points: int = 2
    commission_per_lot: Decimal = Decimal("7.00")
    point: Decimal | None = None
    contract_size: Decimal | None = None

    def resolved_spec(self) -> SymbolSpec:
        default = SymbolSpec.for_symbol(self.symbol)
        return SymbolSpec(
            point=self.point if self.point is not None else default.point,
            contract_size=(
                self.contract_size if self.contract_size is not None else default.contract_size
            ),
        )


@dataclass(frozen=True)
class SimulatedTrade:
    trade_number: int
    symbol: str
    side: str
    volume_lots: Decimal
    entry_time: datetime
    entry_price: Decimal
    exit_time: datetime
    exit_price: Decimal
    sl: Decimal | None
    tp: Decimal | None
    exit_reason: str
    gross_pnl: Decimal
    commission: Decimal
    net_pnl: Decimal
    intra_bar_ambiguous: bool = False


@dataclass(frozen=True)
class EquityPoint:
    time: datetime
    balance: Decimal
    equity: Decimal
    drawdown_pct: Decimal


@dataclass(frozen=True)
class RiskMetrics:
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: Decimal
    net_profit: Decimal
    gross_profit: Decimal
    gross_loss: Decimal
    profit_factor: Decimal | None
    expectancy: Decimal
    max_drawdown_usd: Decimal
    max_drawdown_pct: Decimal
    sharpe_ratio: Decimal
    sortino_ratio: Decimal
    calmar_ratio: Decimal
    cagr_pct: Decimal
    ulcer_index: Decimal
    var_95_pct: Decimal
    cvar_95_pct: Decimal


@dataclass(frozen=True)
class ReconciliationReport:
    ok: bool
    initial_balance: Decimal
    expected_final_balance: Decimal
    actual_final_balance: Decimal
    delta: Decimal
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class BacktestRun:
    id: str
    user_id: str
    strategy_id: str
    strategy_version_id: str
    template_key: str
    params: dict[str, Any]
    symbol: str
    timeframe: str
    initial_balance: Decimal
    spread_points: int
    commission_per_lot: Decimal
    slippage_points: int
    status: RunStatus
    progress_pct: int
    created_at: datetime
    updated_at: datetime
    ambiguous_bars_count: int = 0
    reconciliation_ok: bool | None = None
    reconciliation_delta: Decimal | None = None
    error_message: str | None = None
    metrics: RiskMetrics | None = None
    equity_curve: list[EquityPoint] = field(default_factory=list)
    trades: list[SimulatedTrade] = field(default_factory=list)
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
