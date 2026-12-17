"""HTTP schemas for the backtester API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field

from backtester_service.domain.models import (
    BacktestRun,
    EquityPoint,
    RiskMetrics,
    SimulatedTrade,
)


class CreateBacktestRunIn(BaseModel):
    strategy_id: str = Field(min_length=1, max_length=128)
    strategy_version_id: str | None = Field(default=None, max_length=128)
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=2, max_length=16)
    initial_balance: Decimal = Field(gt=0)
    spread_points: int = Field(default=12, ge=0, le=5000)
    commission_per_lot: Decimal = Field(default=Decimal("7.00"), ge=0)
    slippage_points: int = Field(default=2, ge=0, le=1000)
    start_date: AwareDatetime | None = None
    end_date: AwareDatetime | None = None
    run_sync: bool = False


class ImportCandlesIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=2, max_length=16)
    csv_content: str = Field(min_length=10, max_length=20_000_000)


class ImportCandlesOut(BaseModel):
    symbol: str
    timeframe: str
    candles_imported: int


class CandleSymbolOut(BaseModel):
    symbol: str
    timeframe: str
    count: int
    first_time: datetime | None
    last_time: datetime | None


class SyncCandlesIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=2, max_length=16)
    start_date: AwareDatetime
    end_date: AwareDatetime
    account_ref: str | None = Field(default=None, max_length=128)


class SyncCandlesOut(BaseModel):
    command_id: str
    account_ref: str
    status: str
    symbol: str
    timeframe: str


class CandleSyncStatusOut(BaseModel):
    command_id: str
    status: str
    message: str
    account_ref: str


class RiskMetricsOut(BaseModel):
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    net_profit: float
    gross_profit: float
    gross_loss: float
    profit_factor: float | None
    expectancy: float
    max_drawdown_usd: float
    max_drawdown_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float
    cagr_pct: float
    ulcer_index: float
    var_95_pct: float
    cvar_95_pct: float

    @classmethod
    def from_domain(cls, m: RiskMetrics) -> RiskMetricsOut:
        return cls(
            total_trades=m.total_trades,
            winning_trades=m.winning_trades,
            losing_trades=m.losing_trades,
            win_rate_pct=float(m.win_rate_pct),
            net_profit=float(m.net_profit),
            gross_profit=float(m.gross_profit),
            gross_loss=float(m.gross_loss),
            profit_factor=None if m.profit_factor is None else float(m.profit_factor),
            expectancy=float(m.expectancy),
            max_drawdown_usd=float(m.max_drawdown_usd),
            max_drawdown_pct=float(m.max_drawdown_pct),
            sharpe_ratio=float(m.sharpe_ratio),
            sortino_ratio=float(m.sortino_ratio),
            calmar_ratio=float(m.calmar_ratio),
            cagr_pct=float(m.cagr_pct),
            ulcer_index=float(m.ulcer_index),
            var_95_pct=float(m.var_95_pct),
            cvar_95_pct=float(m.cvar_95_pct),
        )


class EquityPointOut(BaseModel):
    time: datetime
    balance: float
    equity: float
    drawdown_pct: float

    @classmethod
    def from_domain(cls, pt: EquityPoint) -> EquityPointOut:
        return cls(
            time=pt.time,
            balance=float(pt.balance),
            equity=float(pt.equity),
            drawdown_pct=float(pt.drawdown_pct),
        )


class SimulatedTradeOut(BaseModel):
    trade_number: int
    symbol: str
    side: str
    volume_lots: float
    entry_time: datetime
    entry_price: float
    exit_time: datetime
    exit_price: float
    sl: float | None
    tp: float | None
    exit_reason: str
    gross_pnl: float
    commission: float
    net_pnl: float
    intra_bar_ambiguous: bool

    @classmethod
    def from_domain(cls, t: SimulatedTrade) -> SimulatedTradeOut:
        return cls(
            trade_number=t.trade_number,
            symbol=t.symbol,
            side=t.side,
            volume_lots=float(t.volume_lots),
            entry_time=t.entry_time,
            entry_price=float(t.entry_price),
            exit_time=t.exit_time,
            exit_price=float(t.exit_price),
            sl=None if t.sl is None else float(t.sl),
            tp=None if t.tp is None else float(t.tp),
            exit_reason=t.exit_reason,
            gross_pnl=float(t.gross_pnl),
            commission=float(t.commission),
            net_pnl=float(t.net_pnl),
            intra_bar_ambiguous=t.intra_bar_ambiguous,
        )


class BacktestRunSummaryOut(BaseModel):
    id: str
    strategy_id: str
    strategy_version_id: str
    template_key: str
    symbol: str
    timeframe: str
    initial_balance: float
    spread_points: int
    commission_per_lot: float
    slippage_points: int
    status: str
    progress_pct: int
    ambiguous_bars_count: int
    reconciliation_ok: bool | None
    reconciliation_delta: float | None
    error_message: str | None
    metrics: RiskMetricsOut | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime

    @classmethod
    def from_domain(cls, run: BacktestRun) -> BacktestRunSummaryOut:
        return cls(
            id=run.id,
            strategy_id=run.strategy_id,
            strategy_version_id=run.strategy_version_id,
            template_key=run.template_key,
            symbol=run.symbol,
            timeframe=run.timeframe,
            initial_balance=float(run.initial_balance),
            spread_points=run.spread_points,
            commission_per_lot=float(run.commission_per_lot),
            slippage_points=run.slippage_points,
            status=run.status.value,
            progress_pct=run.progress_pct,
            ambiguous_bars_count=run.ambiguous_bars_count,
            reconciliation_ok=run.reconciliation_ok,
            reconciliation_delta=(
                None if run.reconciliation_delta is None else float(run.reconciliation_delta)
            ),
            error_message=run.error_message,
            metrics=None if run.metrics is None else RiskMetricsOut.from_domain(run.metrics),
            created_at=run.created_at,
            started_at=run.started_at,
            completed_at=run.completed_at,
            updated_at=run.updated_at,
        )


class BacktestRunDetailOut(BacktestRunSummaryOut):
    params: dict[str, Any]
    equity_curve: list[EquityPointOut]

    @classmethod
    def from_domain(cls, run: BacktestRun) -> BacktestRunDetailOut:
        base = BacktestRunSummaryOut.from_domain(run)
        return cls(
            **base.model_dump(),
            params=run.params,
            equity_curve=[EquityPointOut.from_domain(pt) for pt in run.equity_curve],
        )


class RunEnvelope(BaseModel):
    run: BacktestRunDetailOut
