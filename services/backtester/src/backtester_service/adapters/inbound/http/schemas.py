"""HTTP schemas for the backtester API (Spec 003 + Spec 010 locked JSON contract)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from backtester_service.domain.models import (
    BacktestBatch,
    BacktestBatchAggregate,
    BacktestRun,
    Bar,
    BatchSymbolItem,
    BenchmarkConfig,
    BenchmarkCurvePoint,
    BenchmarkSuite,
    BootstrapCI,
    BuyAndHoldBenchmark,
    CostSensitivityPoint,
    CostSensitivityReport,
    DataIntegrityReport,
    EquityPoint,
    ExecutionGuards,
    NormalizedEquitySeries,
    PeriodMetrics,
    PeriodStabilityReport,
    RandomMonteCarloBenchmark,
    RepresentativePicks,
    RiskConfig,
    RiskMetrics,
    RunAnalysisBundle,
    SimulatedTrade,
    SymbolSpecOverride,
    TradeChartContext,
    ValidationConfig,
)


def _d_opt(val: float | None) -> Decimal | None:
    return None if val is None else Decimal(str(val))


def _f_opt(val: Decimal | None) -> float | None:
    return None if val is None else float(val)


class RiskConfigSchema(BaseModel):
    sl_mode: Literal["atr_multiple", "pips"] = "atr_multiple"
    sl_atr_mult: float | None = Field(default=None, gt=0)
    sl_pips: float | None = Field(default=None, gt=0)
    tp_mode: Literal["rr_multiple", "atr_multiple", "pips"] = "rr_multiple"
    target_rr: float | None = Field(default=None, gt=0)
    tp_atr_mult: float | None = Field(default=None, gt=0)
    tp_pips: float | None = Field(default=None, gt=0)
    sizing_mode: Literal["fixed_lots", "risk_pct_equity", "risk_usd_fixed"] = "fixed_lots"
    fixed_lots: float | None = Field(default=None, gt=0)
    risk_pct: float | None = Field(default=None, gt=0, le=100)
    risk_usd: float | None = Field(default=None, gt=0)
    be_trigger_r: float | None = Field(default=None, gt=0)
    be_offset_pips: float = Field(default=0.0, ge=0)
    trail_mode: Literal["none", "atr", "r_multiple"] = "none"
    trail_atr_mult: float | None = Field(default=None, gt=0)
    trail_r_mult: float | None = Field(default=None, gt=0)

    def to_domain(self) -> RiskConfig:
        sl_atr = _d_opt(self.sl_atr_mult)
        if self.sl_mode == "atr_multiple" and sl_atr is None:
            sl_atr = Decimal("1.5")
        target_rr = _d_opt(self.target_rr)
        if self.tp_mode == "rr_multiple" and target_rr is None:
            target_rr = Decimal("2.0")
        fixed_lots = _d_opt(self.fixed_lots)
        if self.sizing_mode == "fixed_lots" and fixed_lots is None:
            fixed_lots = Decimal("0.10")
        return RiskConfig(
            sl_mode=self.sl_mode,
            sl_atr_mult=sl_atr,
            sl_pips=_d_opt(self.sl_pips),
            tp_mode=self.tp_mode,
            target_rr=target_rr,
            tp_atr_mult=_d_opt(self.tp_atr_mult),
            tp_pips=_d_opt(self.tp_pips),
            sizing_mode=self.sizing_mode,
            fixed_lots=fixed_lots,
            risk_pct=_d_opt(self.risk_pct),
            risk_usd=_d_opt(self.risk_usd),
            be_trigger_r=_d_opt(self.be_trigger_r),
            be_offset_pips=Decimal(str(self.be_offset_pips)),
            trail_mode=self.trail_mode,
            trail_atr_mult=_d_opt(self.trail_atr_mult),
            trail_r_mult=_d_opt(self.trail_r_mult),
        )

    @classmethod
    def from_domain(cls, rc: RiskConfig) -> RiskConfigSchema:
        return cls(
            sl_mode=rc.sl_mode,
            sl_atr_mult=_f_opt(rc.sl_atr_mult),
            sl_pips=_f_opt(rc.sl_pips),
            tp_mode=rc.tp_mode,
            target_rr=_f_opt(rc.target_rr),
            tp_atr_mult=_f_opt(rc.tp_atr_mult),
            tp_pips=_f_opt(rc.tp_pips),
            sizing_mode=rc.sizing_mode,
            fixed_lots=_f_opt(rc.fixed_lots),
            risk_pct=_f_opt(rc.risk_pct),
            risk_usd=_f_opt(rc.risk_usd),
            be_trigger_r=_f_opt(rc.be_trigger_r),
            be_offset_pips=float(rc.be_offset_pips),
            trail_mode=rc.trail_mode,
            trail_atr_mult=_f_opt(rc.trail_atr_mult),
            trail_r_mult=_f_opt(rc.trail_r_mult),
        )


class ExecutionGuardsSchema(BaseModel):
    session_start_utc: int | None = Field(default=None, ge=0, le=23)
    session_end_utc: int | None = Field(default=None, ge=0, le=23)
    max_spread_pips: float | None = Field(default=None, gt=0)
    max_spread_to_sl_ratio: float = Field(default=0.15, gt=0, le=0.25)

    def to_domain(self) -> ExecutionGuards:
        return ExecutionGuards(
            session_start_utc=self.session_start_utc,
            session_end_utc=self.session_end_utc,
            max_spread_pips=_d_opt(self.max_spread_pips),
            max_spread_to_sl_ratio=Decimal(str(self.max_spread_to_sl_ratio)),
        )

    @classmethod
    def from_domain(cls, g: ExecutionGuards) -> ExecutionGuardsSchema:
        return cls(
            session_start_utc=g.session_start_utc,
            session_end_utc=g.session_end_utc,
            max_spread_pips=_f_opt(g.max_spread_pips),
            max_spread_to_sl_ratio=float(g.max_spread_to_sl_ratio),
        )


class BenchmarkConfigSchema(BaseModel):
    include_buy_and_hold: bool = True
    random_trials: int = Field(default=200, ge=50, le=500)
    random_seed_base: int = 1000

    def to_domain(self) -> BenchmarkConfig:
        return BenchmarkConfig(
            include_buy_and_hold=self.include_buy_and_hold,
            random_trials=self.random_trials,
            random_seed_base=self.random_seed_base,
        )

    @classmethod
    def from_domain(cls, b: BenchmarkConfig) -> BenchmarkConfigSchema:
        return cls(
            include_buy_and_hold=b.include_buy_and_hold,
            random_trials=b.random_trials,
            random_seed_base=b.random_seed_base,
        )


class ValidationConfigSchema(BaseModel):
    validation_mode: Literal["single", "is_oos_split", "train_val_test", "walk_forward"] = "single"
    oos_ratio: float = Field(default=0.30, ge=0.10, le=0.50)
    val_ratio: float = Field(default=0.15, ge=0.05, le=0.40)
    walk_forward_folds: int = Field(default=4, ge=2, le=12)
    embargo_bars: int = Field(default=24, ge=0)
    missing_fill_policy: Literal["none", "ffill"] = "none"
    benchmark_config: BenchmarkConfigSchema = Field(default_factory=BenchmarkConfigSchema)
    cost_sweep_multipliers: list[float] = Field(default_factory=lambda: [0.0, 1.0, 1.5, 2.0, 3.0])
    bootstrap_blocks: int | None = Field(default=None, ge=2)
    effective_trials_count: int | None = Field(default=None, ge=1)

    def to_domain(self) -> ValidationConfig:
        return ValidationConfig(
            validation_mode=self.validation_mode,
            oos_ratio=Decimal(str(self.oos_ratio)),
            val_ratio=Decimal(str(self.val_ratio)),
            walk_forward_folds=self.walk_forward_folds,
            embargo_bars=self.embargo_bars,
            missing_fill_policy=self.missing_fill_policy,
            benchmark_config=self.benchmark_config.to_domain(),
            cost_sweep_multipliers=tuple(Decimal(str(m)) for m in self.cost_sweep_multipliers),
            bootstrap_blocks=self.bootstrap_blocks,
            effective_trials_count=self.effective_trials_count,
        )

    @classmethod
    def from_domain(cls, vc: ValidationConfig) -> ValidationConfigSchema:
        return cls(
            validation_mode=vc.validation_mode,
            oos_ratio=float(vc.oos_ratio),
            val_ratio=float(vc.val_ratio),
            walk_forward_folds=vc.walk_forward_folds,
            embargo_bars=vc.embargo_bars,
            missing_fill_policy=vc.missing_fill_policy,
            benchmark_config=BenchmarkConfigSchema.from_domain(vc.benchmark_config),
            cost_sweep_multipliers=[float(m) for m in vc.cost_sweep_multipliers],
            bootstrap_blocks=vc.bootstrap_blocks,
            effective_trials_count=vc.effective_trials_count,
        )


class SymbolSpecOverrideSchema(BaseModel):
    pip_size: float | None = Field(default=None, gt=0)
    tick_size: float | None = Field(default=None, gt=0)
    lot_step: float | None = Field(default=None, gt=0)
    min_lot: float | None = Field(default=None, gt=0)
    max_lot: float | None = Field(default=None, gt=0)
    contract_size: float | None = Field(default=None, gt=0)
    swap_long_per_lot_night: float | None = None
    swap_short_per_lot_night: float | None = None
    triple_swap_weekday: int = Field(default=2, ge=0, le=6)
    rollover_hour_utc: int = Field(default=21, ge=0, le=23)

    def to_domain(self) -> SymbolSpecOverride:
        return SymbolSpecOverride(
            pip_size=_d_opt(self.pip_size),
            tick_size=_d_opt(self.tick_size),
            lot_step=_d_opt(self.lot_step),
            min_lot=_d_opt(self.min_lot),
            max_lot=_d_opt(self.max_lot),
            contract_size=_d_opt(self.contract_size),
            swap_long_per_lot_night=_d_opt(self.swap_long_per_lot_night),
            swap_short_per_lot_night=_d_opt(self.swap_short_per_lot_night),
            triple_swap_weekday=self.triple_swap_weekday,
            rollover_hour_utc=self.rollover_hour_utc,
        )

    @classmethod
    def from_domain(cls, ov: SymbolSpecOverride) -> SymbolSpecOverrideSchema:
        return cls(
            pip_size=_f_opt(ov.pip_size),
            tick_size=_f_opt(ov.tick_size),
            lot_step=_f_opt(ov.lot_step),
            min_lot=_f_opt(ov.min_lot),
            max_lot=_f_opt(ov.max_lot),
            contract_size=_f_opt(ov.contract_size),
            swap_long_per_lot_night=_f_opt(ov.swap_long_per_lot_night),
            swap_short_per_lot_night=_f_opt(ov.swap_short_per_lot_night),
            triple_swap_weekday=ov.triple_swap_weekday,
            rollover_hour_utc=ov.rollover_hour_utc,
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
    risk_config: RiskConfigSchema | None = None
    execution_guards: ExecutionGuardsSchema | None = None
    validation_config: ValidationConfigSchema | None = None
    symbol_spec: SymbolSpecOverrideSchema | None = None
    params_override: dict[str, Any] | None = None


class SetRunFavoriteIn(BaseModel):
    is_favorite: bool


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


class RepresentativePicksOut(BaseModel):
    winning_tp: int | None = None
    losing_sl: int | None = None
    signal_close: int | None = None

    @classmethod
    def from_domain(cls, p: RepresentativePicks) -> RepresentativePicksOut:
        return cls(
            winning_tp=p.winning_tp,
            losing_sl=p.losing_sl,
            signal_close=p.signal_close,
        )


class DataIntegrityReportOut(BaseModel):
    bars_count: int
    start_utc: datetime | None
    end_utc: datetime | None
    is_strictly_monotonic: bool
    duplicate_timestamps_count: int
    missing_calendar_bars_count: int
    ohlc_invariant_valid: bool
    non_positive_price_or_volume_count: int
    missing_fill_policy: Literal["none", "ffill"]
    passed: bool

    @classmethod
    def from_domain(cls, d: DataIntegrityReport) -> DataIntegrityReportOut:
        return cls(
            bars_count=d.bars_count,
            start_utc=d.start_utc,
            end_utc=d.end_utc,
            is_strictly_monotonic=d.is_strictly_monotonic,
            duplicate_timestamps_count=d.duplicate_timestamps_count,
            missing_calendar_bars_count=d.missing_calendar_bars_count,
            ohlc_invariant_valid=d.ohlc_invariant_valid,
            non_positive_price_or_volume_count=d.non_positive_price_or_volume_count,
            missing_fill_policy=d.missing_fill_policy,
            passed=d.passed,
        )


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
    avg_r: float | None = None
    expectancy_r: float | None = None
    sqn: float | None = None
    payoff_ratio: float | None = None
    total_swap_usd: float = 0.0
    skipped_risk_too_small_count: int = 0
    spread_blocked_count: int = 0
    exposure_pct: float = 0.0
    turnover_per_30d: float = 0.0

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
            avg_r=_f_opt(m.avg_r),
            expectancy_r=_f_opt(m.expectancy_r),
            sqn=_f_opt(m.sqn),
            payoff_ratio=_f_opt(m.payoff_ratio),
            total_swap_usd=float(m.total_swap_usd),
            skipped_risk_too_small_count=m.skipped_risk_too_small_count,
            spread_blocked_count=m.spread_blocked_count,
            exposure_pct=float(m.exposure_pct),
            turnover_per_30d=float(m.turnover_per_30d),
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
    initial_sl: float | None = None
    final_sl: float | None = None
    initial_risk_usd: float | None = None
    r_multiple: float | None = None
    swap_usd: float = 0.0
    be_triggered_at: datetime | None = None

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
            initial_sl=_f_opt(t.initial_sl),
            final_sl=_f_opt(t.final_sl),
            initial_risk_usd=_f_opt(t.initial_risk_usd),
            r_multiple=_f_opt(t.r_multiple),
            swap_usd=float(t.swap_usd),
            be_triggered_at=t.be_triggered_at,
        )


class BacktestRunSummaryOut(BaseModel):
    id: str
    strategy_id: str
    strategy_version_id: str
    template_key: str | None = None
    strategy_kind: str = "template"
    definition_sha256: str | None = None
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
    validation_mode: str = "single"
    warnings: list[str] = Field(default_factory=list)
    data_integrity_passed: bool | None = None
    representative_picks: RepresentativePicksOut | None = None
    is_favorite: bool = False
    start_date: datetime | None = None
    end_date: datetime | None = None

    @classmethod
    def from_domain(cls, run: BacktestRun) -> BacktestRunSummaryOut:
        return cls(
            id=run.id,
            strategy_id=run.strategy_id,
            strategy_version_id=run.strategy_version_id,
            template_key=run.template_key,
            strategy_kind=run.strategy_kind,
            definition_sha256=run.definition_sha256,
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
            validation_mode=run.validation_mode,
            warnings=list(run.warnings),
            data_integrity_passed=run.data_integrity_passed,
            representative_picks=(
                None
                if run.representative_picks is None
                else RepresentativePicksOut.from_domain(run.representative_picks)
            ),
            is_favorite=run.is_favorite,
            start_date=run.start_date,
            end_date=run.end_date,
        )


class BacktestRunDetailOut(BacktestRunSummaryOut):
    params: dict[str, Any]
    equity_curve: list[EquityPointOut]
    risk_config: RiskConfigSchema | None = None
    execution_guards: ExecutionGuardsSchema | None = None
    validation_config: ValidationConfigSchema | None = None
    symbol_spec: SymbolSpecOverrideSchema | None = None
    data_integrity: DataIntegrityReportOut | None = None
    is_metrics: RiskMetricsOut | None = None
    oos_metrics: RiskMetricsOut | None = None

    @classmethod
    def from_domain(cls, run: BacktestRun) -> BacktestRunDetailOut:
        base = BacktestRunSummaryOut.from_domain(run)
        return cls(
            **base.model_dump(),
            params=run.params,
            equity_curve=[EquityPointOut.from_domain(pt) for pt in run.equity_curve],
            risk_config=(
                None if run.risk_config is None else RiskConfigSchema.from_domain(run.risk_config)
            ),
            execution_guards=(
                None
                if run.execution_guards is None
                else ExecutionGuardsSchema.from_domain(run.execution_guards)
            ),
            validation_config=(
                None
                if run.validation_config is None
                else ValidationConfigSchema.from_domain(run.validation_config)
            ),
            symbol_spec=(
                None
                if run.symbol_spec is None
                else SymbolSpecOverrideSchema.from_domain(run.symbol_spec)
            ),
            data_integrity=(
                None
                if run.data_integrity is None
                else DataIntegrityReportOut.from_domain(run.data_integrity)
            ),
            is_metrics=(
                None if run.is_metrics is None else RiskMetricsOut.from_domain(run.is_metrics)
            ),
            oos_metrics=(
                None if run.oos_metrics is None else RiskMetricsOut.from_domain(run.oos_metrics)
            ),
        )


class RunEnvelope(BaseModel):
    run: BacktestRunDetailOut


class BenchmarkEquityPointOut(BaseModel):
    time: datetime
    equity: float

    @classmethod
    def from_domain(cls, pt: BenchmarkCurvePoint) -> BenchmarkEquityPointOut:
        return cls(time=pt.time, equity=float(pt.equity))


class BuyAndHoldBenchmarkOut(BaseModel):
    final_balance: float
    return_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    exposure_pct: float
    n_trades: int

    @classmethod
    def from_domain(cls, bh: BuyAndHoldBenchmark) -> BuyAndHoldBenchmarkOut:
        return cls(
            final_balance=float(bh.final_balance),
            return_pct=float(bh.return_pct),
            max_drawdown_pct=float(bh.max_drawdown_pct),
            sharpe_ratio=float(bh.sharpe_ratio),
            exposure_pct=float(bh.exposure_pct),
            n_trades=bh.n_trades,
        )


class RandomMonteCarloBenchmarkOut(BaseModel):
    trials: int
    mean_return_pct: float
    median_return_pct: float
    p_random_beats_bh: float
    strategy_skill_percentile: float
    p05_equity_curve: list[BenchmarkEquityPointOut]
    median_equity_curve: list[BenchmarkEquityPointOut]
    p95_equity_curve: list[BenchmarkEquityPointOut]

    @classmethod
    def from_domain(cls, mc: RandomMonteCarloBenchmark) -> RandomMonteCarloBenchmarkOut:
        return cls(
            trials=mc.trials,
            mean_return_pct=float(mc.mean_return_pct),
            median_return_pct=float(mc.median_return_pct),
            p_random_beats_bh=float(mc.p_random_beats_bh),
            strategy_skill_percentile=float(mc.strategy_skill_percentile),
            p05_equity_curve=[
                BenchmarkEquityPointOut.from_domain(pt) for pt in mc.p05_equity_curve
            ],
            median_equity_curve=[
                BenchmarkEquityPointOut.from_domain(pt) for pt in mc.median_equity_curve
            ],
            p95_equity_curve=[
                BenchmarkEquityPointOut.from_domain(pt) for pt in mc.p95_equity_curve
            ],
        )


class BenchmarkSuiteOut(BaseModel):
    buy_and_hold: BuyAndHoldBenchmarkOut
    random_monte_carlo: RandomMonteCarloBenchmarkOut
    strategy_exposure_pct: float
    turnover_per_30d: float
    delta_vs_bh_pp: float

    @classmethod
    def from_domain(cls, bs: BenchmarkSuite) -> BenchmarkSuiteOut:
        return cls(
            buy_and_hold=BuyAndHoldBenchmarkOut.from_domain(bs.buy_and_hold),
            random_monte_carlo=RandomMonteCarloBenchmarkOut.from_domain(bs.random_monte_carlo),
            strategy_exposure_pct=float(bs.strategy_exposure_pct),
            turnover_per_30d=float(bs.turnover_per_30d),
            delta_vs_bh_pp=float(bs.delta_vs_bh_pp),
        )


class PeriodMetricsOut(BaseModel):
    label: str
    start_utc: datetime
    end_utc: datetime
    bars_count: int
    return_pct: float
    bh_return_pct: float
    delta_vs_bh_pp: float
    sharpe_ratio: float
    max_drawdown_pct: float
    n_trades: int
    exposure_pct: float
    is_sharpe_ratio: float | None = None

    @classmethod
    def from_domain(cls, pm: PeriodMetrics) -> PeriodMetricsOut:
        return cls(
            label=pm.label,
            start_utc=pm.start_utc,
            end_utc=pm.end_utc,
            bars_count=pm.bars_count,
            return_pct=float(pm.return_pct),
            bh_return_pct=float(pm.bh_return_pct),
            delta_vs_bh_pp=float(pm.delta_vs_bh_pp),
            sharpe_ratio=float(pm.sharpe_ratio),
            max_drawdown_pct=float(pm.max_drawdown_pct),
            n_trades=pm.n_trades,
            exposure_pct=float(pm.exposure_pct),
            is_sharpe_ratio=_f_opt(pm.is_sharpe_ratio),
        )


class BootstrapCIOut(BaseModel):
    return_pct_low: float
    return_pct_high: float
    sharpe_low: float
    sharpe_high: float
    block_length: int
    n_resamples: int

    @classmethod
    def from_domain(cls, ci: BootstrapCI) -> BootstrapCIOut:
        return cls(
            return_pct_low=float(ci.return_pct_low),
            return_pct_high=float(ci.return_pct_high),
            sharpe_low=float(ci.sharpe_low),
            sharpe_high=float(ci.sharpe_high),
            block_length=ci.block_length,
            n_resamples=ci.n_resamples,
        )


class PeriodStabilityReportOut(BaseModel):
    validation_mode: Literal["single", "is_oos_split", "train_val_test", "walk_forward"]
    embargo_bars: int
    periods: list[PeriodMetricsOut]
    overfitting_ratio: float | None
    effective_trials_count: int
    deflated_sharpe_ratio: float | None
    bootstrap_ci_95: BootstrapCIOut | None
    overfit_warning: bool

    @classmethod
    def from_domain(cls, ps: PeriodStabilityReport) -> PeriodStabilityReportOut:
        return cls(
            validation_mode=ps.validation_mode,
            embargo_bars=ps.embargo_bars,
            periods=[PeriodMetricsOut.from_domain(p) for p in ps.periods],
            overfitting_ratio=_f_opt(ps.overfitting_ratio),
            effective_trials_count=ps.effective_trials_count,
            deflated_sharpe_ratio=_f_opt(ps.deflated_sharpe_ratio),
            bootstrap_ci_95=(
                None
                if ps.bootstrap_ci_95 is None
                else BootstrapCIOut.from_domain(ps.bootstrap_ci_95)
            ),
            overfit_warning=ps.overfit_warning,
        )


class RunBenchmarksOut(BaseModel):
    run_id: str
    data_integrity: DataIntegrityReportOut | None = None
    benchmark_suite: BenchmarkSuiteOut | None = None
    period_stability: PeriodStabilityReportOut | None = None

    @classmethod
    def from_domain(cls, bundle: RunAnalysisBundle) -> RunBenchmarksOut:
        return cls(
            run_id=bundle.run_id,
            data_integrity=(
                None
                if bundle.data_integrity is None
                else DataIntegrityReportOut.from_domain(bundle.data_integrity)
            ),
            benchmark_suite=(
                None
                if bundle.benchmark_suite is None
                else BenchmarkSuiteOut.from_domain(bundle.benchmark_suite)
            ),
            period_stability=(
                None
                if bundle.period_stability is None
                else PeriodStabilityReportOut.from_domain(bundle.period_stability)
            ),
        )


class CostSensitivityPointOut(BaseModel):
    multiplier: float
    effective_commission_bps: float
    effective_spread_pips: float
    return_pct: float
    net_pnl_usd: float
    sharpe_ratio: float
    n_trades: int
    cost_drag_pp: float

    @classmethod
    def from_domain(cls, pt: CostSensitivityPoint) -> CostSensitivityPointOut:
        return cls(
            multiplier=float(pt.multiplier),
            effective_commission_bps=float(pt.effective_commission_bps),
            effective_spread_pips=float(pt.effective_spread_pips),
            return_pct=float(pt.return_pct),
            net_pnl_usd=float(pt.net_pnl_usd),
            sharpe_ratio=float(pt.sharpe_ratio),
            n_trades=pt.n_trades,
            cost_drag_pp=float(pt.cost_drag_pp),
        )


class CostSensitivityReportOut(BaseModel):
    points: list[CostSensitivityPointOut]
    cost_drag_pp_at_1x: float
    breakeven_friction_multiplier: float | None

    @classmethod
    def from_domain(cls, cs: CostSensitivityReport) -> CostSensitivityReportOut:
        return cls(
            points=[CostSensitivityPointOut.from_domain(pt) for pt in cs.points],
            cost_drag_pp_at_1x=float(cs.cost_drag_pp_at_1x),
            breakeven_friction_multiplier=_f_opt(cs.breakeven_friction_multiplier),
        )


class RunCostSensitivityOut(BaseModel):
    run_id: str
    cost_sensitivity: CostSensitivityReportOut | None = None

    @classmethod
    def from_domain(cls, bundle: RunAnalysisBundle) -> RunCostSensitivityOut:
        return cls(
            run_id=bundle.run_id,
            cost_sensitivity=(
                None
                if bundle.cost_sensitivity is None
                else CostSensitivityReportOut.from_domain(bundle.cost_sensitivity)
            ),
        )


class TradeContextSummaryOut(BaseModel):
    trade_number: int
    symbol: str
    side: str
    volume_lots: float
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    sl_price: float | None
    initial_sl: float | None
    final_sl: float | None
    tp_price: float | None
    be_triggered_at: datetime | None
    initial_risk_usd: float | None
    r_multiple: float | None
    gross_pnl: float
    commission: float
    swap_usd: float
    net_pnl: float
    exit_reason: str
    intra_bar_ambiguous: bool

    @classmethod
    def from_domain(cls, t: SimulatedTrade) -> TradeContextSummaryOut:
        return cls(
            trade_number=t.trade_number,
            symbol=t.symbol,
            side=t.side,
            volume_lots=float(t.volume_lots),
            entry_time=t.entry_time,
            exit_time=t.exit_time,
            entry_price=float(t.entry_price),
            exit_price=float(t.exit_price),
            sl_price=_f_opt(t.sl),
            initial_sl=_f_opt(t.initial_sl),
            final_sl=_f_opt(t.final_sl),
            tp_price=_f_opt(t.tp),
            be_triggered_at=t.be_triggered_at,
            initial_risk_usd=_f_opt(t.initial_risk_usd),
            r_multiple=_f_opt(t.r_multiple),
            gross_pnl=float(t.gross_pnl),
            commission=float(t.commission),
            swap_usd=float(t.swap_usd),
            net_pnl=float(t.net_pnl),
            exit_reason=t.exit_reason,
            intra_bar_ambiguous=t.intra_bar_ambiguous,
        )


class OhlcvBarOut(BaseModel):
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int

    @classmethod
    def from_domain(cls, b: Bar) -> OhlcvBarOut:
        return cls(
            time=b.time,
            open=float(b.open),
            high=float(b.high),
            low=float(b.low),
            close=float(b.close),
            volume=b.volume,
        )


class TradeChartContextOut(BaseModel):
    trade: TradeContextSummaryOut
    bars: list[OhlcvBarOut]
    entry_bar_index: int
    exit_bar_index: int
    window_truncated: bool
    anchor_gap_bars: int

    @classmethod
    def from_domain(cls, ctx: TradeChartContext) -> TradeChartContextOut:
        return cls(
            trade=TradeContextSummaryOut.from_domain(ctx.trade),
            bars=[OhlcvBarOut.from_domain(b) for b in ctx.bars],
            entry_bar_index=ctx.entry_bar_index,
            exit_bar_index=ctx.exit_bar_index,
            window_truncated=ctx.window_truncated,
            anchor_gap_bars=ctx.anchor_gap_bars,
        )


class RigorRunOut(BaseModel):
    run_id: str
    strategy_id: str
    strategy_version_id: str
    strategy_kind: str
    definition_sha256: str | None = None
    status: str
    validation_mode: str
    data_integrity_passed: bool
    has_benchmark_suite: bool
    has_period_stability: bool
    cost_sensitivity_multipliers: list[float]


class RigorRunEnvelope(BaseModel):
    run: RigorRunOut | None = None


class CreateBacktestBatchIn(BaseModel):
    strategy_id: str = Field(min_length=1, max_length=128)
    strategy_version_id: str | None = Field(default=None, max_length=128)
    symbols: list[str] = Field(min_length=1, max_length=20)
    timeframe: str = Field(min_length=2, max_length=16)
    initial_balance: Decimal = Field(gt=0)
    spread_points: int = Field(default=12, ge=0, le=5000)
    commission_per_lot: Decimal = Field(default=Decimal("7.00"), ge=0)
    slippage_points: int = Field(default=2, ge=0, le=1000)
    start_date: AwareDatetime | None = None
    end_date: AwareDatetime | None = None
    run_sync: bool = False
    risk_config: RiskConfigSchema | None = None
    execution_guards: ExecutionGuardsSchema | None = None
    validation_config: ValidationConfigSchema | None = None
    per_symbol_specs: dict[str, SymbolSpecOverrideSchema] | None = None
    params_override: dict[str, Any] | None = None


class BatchSymbolItemOut(BaseModel):
    symbol: str
    run_id: str
    asset_class: str
    spec_source: Literal["override", "default"]
    status: str
    error_message: str | None = None
    net_profit: float | None = None
    return_pct: float | None = None
    profit_factor: float | None = None
    sharpe_ratio: float | None = None
    max_drawdown_pct: float | None = None
    win_rate_pct: float | None = None
    expectancy_r: float | None = None
    total_trades: int = 0
    passed: bool = False

    @classmethod
    def from_domain(cls, item: BatchSymbolItem) -> BatchSymbolItemOut:
        return cls(
            symbol=item.symbol,
            run_id=item.run_id,
            asset_class=item.asset_class.value,
            spec_source=item.spec_source,
            status=item.status.value,
            error_message=item.error_message,
            net_profit=_f_opt(item.net_profit),
            return_pct=_f_opt(item.return_pct),
            profit_factor=_f_opt(item.profit_factor),
            sharpe_ratio=_f_opt(item.sharpe_ratio),
            max_drawdown_pct=_f_opt(item.max_drawdown_pct),
            win_rate_pct=_f_opt(item.win_rate_pct),
            expectancy_r=_f_opt(item.expectancy_r),
            total_trades=item.total_trades,
            passed=item.passed,
        )


class NormalizedPointOut(BaseModel):
    time: datetime
    return_pct: float


class NormalizedEquitySeriesOut(BaseModel):
    symbol: str
    points: list[NormalizedPointOut]

    @classmethod
    def from_domain(cls, series: NormalizedEquitySeries) -> NormalizedEquitySeriesOut:
        return cls(
            symbol=series.symbol,
            points=[
                NormalizedPointOut(time=ts, return_pct=float(val)) for ts, val in series.points
            ],
        )


class BacktestBatchAggregateOut(BaseModel):
    total_symbols: int
    completed_symbols: int
    failed_symbols: int
    passed_symbols: int
    pass_rate_pct: float
    median_profit_factor: float | None = None
    mean_expectancy_r: float | None = None
    mean_return_pct: float | None = None
    worst_max_drawdown_pct: float | None = None
    best_symbol: str | None = None
    worst_symbol: str | None = None
    symbol_curves: list[NormalizedEquitySeriesOut] = Field(default_factory=list)
    composite_curve: list[NormalizedPointOut] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, agg: BacktestBatchAggregate) -> BacktestBatchAggregateOut:
        return cls(
            total_symbols=agg.total_symbols,
            completed_symbols=agg.completed_symbols,
            failed_symbols=agg.failed_symbols,
            passed_symbols=agg.passed_symbols,
            pass_rate_pct=float(agg.pass_rate_pct),
            median_profit_factor=_f_opt(agg.median_profit_factor),
            mean_expectancy_r=_f_opt(agg.mean_expectancy_r),
            mean_return_pct=_f_opt(agg.mean_return_pct),
            worst_max_drawdown_pct=_f_opt(agg.worst_max_drawdown_pct),
            best_symbol=agg.best_symbol,
            worst_symbol=agg.worst_symbol,
            symbol_curves=[NormalizedEquitySeriesOut.from_domain(s) for s in agg.symbol_curves],
            composite_curve=[
                NormalizedPointOut(time=ts, return_pct=float(val))
                for ts, val in agg.composite_curve
            ],
        )


class BacktestBatchSummaryOut(BaseModel):
    id: str
    strategy_id: str
    strategy_version_id: str
    strategy_name: str
    timeframe: str
    symbols: list[str]
    initial_balance: float
    status: str
    total_symbols: int
    completed_symbols: int
    failed_symbols: int
    passed_symbols: int
    pass_rate_pct: float
    mean_return_pct: float | None = None
    median_profit_factor: float | None = None
    best_symbol: str | None = None
    is_favorite: bool = False
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None

    @classmethod
    def from_domain(cls, batch: BacktestBatch) -> BacktestBatchSummaryOut:
        completed = sum(1 for it in batch.items if it.status.value == "completed")
        failed = sum(1 for it in batch.items if it.status.value == "failed")
        passed = sum(1 for it in batch.items if it.passed)
        agg = batch.aggregate
        return cls(
            id=batch.id,
            strategy_id=batch.strategy_id,
            strategy_version_id=batch.strategy_version_id,
            strategy_name=batch.strategy_name,
            timeframe=batch.timeframe,
            symbols=list(batch.symbols),
            initial_balance=float(batch.initial_balance),
            status=batch.status.value,
            total_symbols=len(batch.symbols),
            completed_symbols=agg.completed_symbols if agg is not None else completed,
            failed_symbols=agg.failed_symbols if agg is not None else failed,
            passed_symbols=agg.passed_symbols if agg is not None else passed,
            pass_rate_pct=float(agg.pass_rate_pct) if agg is not None else 0.0,
            mean_return_pct=_f_opt(agg.mean_return_pct) if agg is not None else None,
            median_profit_factor=_f_opt(agg.median_profit_factor) if agg is not None else None,
            best_symbol=agg.best_symbol if agg is not None else None,
            is_favorite=batch.is_favorite,
            created_at=batch.created_at,
            started_at=batch.started_at,
            completed_at=batch.completed_at,
            start_date=batch.start_date,
            end_date=batch.end_date,
        )


class BacktestBatchDetailOut(BacktestBatchSummaryOut):
    items: list[BatchSymbolItemOut] = Field(default_factory=list)
    aggregate: BacktestBatchAggregateOut | None = None
    error_message: str | None = None

    @classmethod
    def from_domain(cls, batch: BacktestBatch) -> BacktestBatchDetailOut:
        summary = BacktestBatchSummaryOut.from_domain(batch)
        return cls(
            **summary.model_dump(),
            items=[BatchSymbolItemOut.from_domain(it) for it in batch.items],
            aggregate=(
                None
                if batch.aggregate is None
                else BacktestBatchAggregateOut.from_domain(batch.aggregate)
            ),
            error_message=batch.error_message,
        )


class BatchEnvelope(BaseModel):
    batch: BacktestBatchDetailOut
