"""Backtester domain entities: causal bars, risk config, benchmarks, and runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class BatchStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL_FAILED = "partial_failed"
    FAILED = "failed"


class AssetClass(StrEnum):
    FOREX = "forex"
    FOREX_JPY = "forex_jpy"
    METALS = "metals"
    INDICES = "indices"
    ENERGY = "energy"
    CRYPTO = "crypto"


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
    exit_long: bool = False
    exit_short: bool = False


@dataclass(frozen=True, init=False)
class SymbolSpec:
    symbol: str
    pip_size: Decimal
    tick_size: Decimal
    lot_step: Decimal
    min_lot: Decimal
    max_lot: Decimal
    contract_size: Decimal
    swap_long_per_lot_night: Decimal
    swap_short_per_lot_night: Decimal
    triple_swap_weekday: int
    rollover_hour_utc: int

    def __init__(
        self,
        symbol: str | Decimal = "EURUSD",
        pip_size: Decimal | None = None,
        tick_size: Decimal | None = None,
        lot_step: Decimal = Decimal("0.01"),
        min_lot: Decimal = Decimal("0.01"),
        max_lot: Decimal = Decimal("100.00"),
        contract_size: Decimal = Decimal("100_000"),
        swap_long_per_lot_night: Decimal = Decimal("0.00"),
        swap_short_per_lot_night: Decimal = Decimal("0.00"),
        triple_swap_weekday: int = 2,
        rollover_hour_utc: int = 21,
        *,
        point: Decimal | None = None,
    ) -> None:
        # Preserve Spec 003 2-arg positional call: SymbolSpec(point, contract_size)
        if isinstance(symbol, Decimal):
            resolved_tick = symbol
            resolved_contract = pip_size if isinstance(pip_size, Decimal) else contract_size
            resolved_symbol = "EURUSD"
            resolved_pip = (
                Decimal("0.01") if resolved_tick >= Decimal("0.001") else Decimal("0.0001")
            )
        else:
            resolved_symbol = symbol
            resolved_contract = contract_size
            resolved_tick = (
                tick_size
                if tick_size is not None
                else (point if point is not None else Decimal("0.00001"))
            )
            if pip_size is not None:
                resolved_pip = pip_size
            else:
                upper = resolved_symbol.strip().upper()
                resolved_pip = (
                    Decimal("0.01")
                    if ("JPY" in upper or "XAU" in upper or "GOLD" in upper)
                    else Decimal("0.0001")
                )

        object.__setattr__(self, "symbol", resolved_symbol)
        object.__setattr__(self, "pip_size", resolved_pip)
        object.__setattr__(self, "tick_size", resolved_tick)
        object.__setattr__(self, "lot_step", lot_step)
        object.__setattr__(self, "min_lot", min_lot)
        object.__setattr__(self, "max_lot", max_lot)
        object.__setattr__(self, "contract_size", resolved_contract)
        object.__setattr__(self, "swap_long_per_lot_night", swap_long_per_lot_night)
        object.__setattr__(self, "swap_short_per_lot_night", swap_short_per_lot_night)
        object.__setattr__(self, "triple_swap_weekday", triple_swap_weekday)
        object.__setattr__(self, "rollover_hour_utc", rollover_hour_utc)

    @property
    def point(self) -> Decimal:
        return self.tick_size

    @classmethod
    def classify_asset_class(cls, symbol: str) -> AssetClass:
        upper = symbol.strip().upper()
        if any(tag in upper for tag in ("XAU", "GOLD", "XAG", "SILVER")):
            return AssetClass.METALS
        if any(
            tag in upper
            for tag in (
                "NAS100",
                "USTEC",
                "US100",
                "US30",
                "DJ30",
                "WS30",
                "SPX500",
                "US500",
                "SP500",
                "GER40",
                "DE40",
                "DAX",
                "UK100",
                "FTSE",
                "JP225",
                "NIKKEI",
            )
        ):
            return AssetClass.INDICES
        if any(tag in upper for tag in ("USOIL", "UKOIL", "WTI", "BRENT", "XTI", "XBR")):
            return AssetClass.ENERGY
        if any(tag in upper for tag in ("BTC", "ETH", "SOL", "LTC", "XRP", "BNB", "ADA")):
            return AssetClass.CRYPTO
        if "JPY" in upper:
            return AssetClass.FOREX_JPY
        return AssetClass.FOREX

    @classmethod
    def for_symbol(cls, symbol: str) -> SymbolSpec:
        upper = symbol.strip().upper() or "EURUSD"
        asset_class = cls.classify_asset_class(upper)
        if asset_class == AssetClass.METALS:
            if "XAG" in upper or "SILVER" in upper:
                return cls(
                    symbol=upper,
                    pip_size=Decimal("0.01"),
                    tick_size=Decimal("0.001"),
                    contract_size=Decimal("5000"),
                )
            return cls(
                symbol=upper,
                pip_size=Decimal("0.01"),
                tick_size=Decimal("0.01"),
                contract_size=Decimal("100"),
            )
        if asset_class == AssetClass.INDICES:
            return cls(
                symbol=upper,
                pip_size=Decimal("1.0"),
                tick_size=Decimal("0.1"),
                contract_size=Decimal("1"),
            )
        if asset_class == AssetClass.ENERGY:
            return cls(
                symbol=upper,
                pip_size=Decimal("0.01"),
                tick_size=Decimal("0.01"),
                contract_size=Decimal("1000"),
            )
        if asset_class == AssetClass.CRYPTO:
            pip = (
                Decimal("1.0")
                if "BTC" in upper
                else Decimal("0.1")
                if "ETH" in upper
                else Decimal("0.01")
            )
            tick = Decimal("0.01") if pip >= Decimal("0.1") else Decimal("0.001")
            return cls(
                symbol=upper,
                pip_size=pip,
                tick_size=tick,
                contract_size=Decimal("1"),
            )
        if asset_class == AssetClass.FOREX_JPY:
            return cls(
                symbol=upper,
                pip_size=Decimal("0.01"),
                tick_size=Decimal("0.001"),
                contract_size=Decimal("100_000"),
            )
        return cls(
            symbol=upper,
            pip_size=Decimal("0.0001"),
            tick_size=Decimal("0.00001"),
            contract_size=Decimal("100_000"),
        )


@dataclass(frozen=True)
class SymbolSpecOverride:
    pip_size: Decimal | None = None
    tick_size: Decimal | None = None
    lot_step: Decimal | None = None
    min_lot: Decimal | None = None
    max_lot: Decimal | None = None
    contract_size: Decimal | None = None
    swap_long_per_lot_night: Decimal | None = None
    swap_short_per_lot_night: Decimal | None = None
    triple_swap_weekday: int = 2
    rollover_hour_utc: int = 21


@dataclass(frozen=True)
class RiskConfig:
    sl_mode: Literal["atr_multiple", "pips"] = "atr_multiple"
    sl_atr_mult: Decimal | None = Decimal("1.5")
    sl_pips: Decimal | None = None
    tp_mode: Literal["rr_multiple", "atr_multiple", "pips"] = "rr_multiple"
    target_rr: Decimal | None = Decimal("2.0")
    tp_atr_mult: Decimal | None = None
    tp_pips: Decimal | None = None
    sizing_mode: Literal["fixed_lots", "risk_pct_equity", "risk_usd_fixed"] = "fixed_lots"
    fixed_lots: Decimal | None = Decimal("0.10")
    risk_pct: Decimal | None = None
    risk_usd: Decimal | None = None
    be_trigger_r: Decimal | None = None
    be_offset_pips: Decimal = Decimal("0")
    trail_mode: Literal["none", "atr", "r_multiple"] = "none"
    trail_atr_mult: Decimal | None = None
    trail_r_mult: Decimal | None = None


@dataclass(frozen=True)
class ExecutionGuards:
    session_start_utc: int | None = None
    session_end_utc: int | None = None
    max_spread_pips: Decimal | None = None
    max_spread_to_sl_ratio: Decimal = Decimal("0.15")


@dataclass(frozen=True)
class BenchmarkConfig:
    include_buy_and_hold: bool = True
    random_trials: int = 200
    random_seed_base: int = 1000


@dataclass(frozen=True)
class ValidationConfig:
    validation_mode: Literal["single", "is_oos_split", "train_val_test", "walk_forward"] = "single"
    oos_ratio: Decimal = Decimal("0.30")
    val_ratio: Decimal = Decimal("0.15")
    walk_forward_folds: int = 4
    embargo_bars: int = 24
    missing_fill_policy: Literal["none", "ffill"] = "none"
    benchmark_config: BenchmarkConfig = field(default_factory=BenchmarkConfig)
    cost_sweep_multipliers: tuple[Decimal, ...] = (
        Decimal("0"),
        Decimal("1.0"),
        Decimal("1.5"),
        Decimal("2.0"),
        Decimal("3.0"),
    )
    bootstrap_blocks: int | None = None
    effective_trials_count: int | None = None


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
    risk_config: RiskConfig | None = None
    execution_guards: ExecutionGuards | None = None
    symbol_spec: SymbolSpecOverride | None = None
    apply_spread_guards_at_base_spread: bool = False
    spread_multiplier: Decimal = Decimal("1")
    base_spread_points: int | None = None

    def resolved_spec(self) -> SymbolSpec:
        default = SymbolSpec.for_symbol(self.symbol)
        ov = self.symbol_spec
        tick_size = (
            ov.tick_size
            if ov is not None and ov.tick_size is not None
            else (self.point if self.point is not None else default.tick_size)
        )
        pip_size = (
            ov.pip_size
            if ov is not None and ov.pip_size is not None
            else (self.point if self.point is not None and ov is None else default.pip_size)
        )
        contract_size = (
            ov.contract_size
            if ov is not None and ov.contract_size is not None
            else (self.contract_size if self.contract_size is not None else default.contract_size)
        )
        return SymbolSpec(
            symbol=default.symbol,
            pip_size=pip_size,
            tick_size=tick_size,
            lot_step=ov.lot_step if ov and ov.lot_step is not None else default.lot_step,
            min_lot=ov.min_lot if ov and ov.min_lot is not None else default.min_lot,
            max_lot=ov.max_lot if ov and ov.max_lot is not None else default.max_lot,
            contract_size=contract_size,
            swap_long_per_lot_night=(
                ov.swap_long_per_lot_night
                if ov and ov.swap_long_per_lot_night is not None
                else default.swap_long_per_lot_night
            ),
            swap_short_per_lot_night=(
                ov.swap_short_per_lot_night
                if ov and ov.swap_short_per_lot_night is not None
                else default.swap_short_per_lot_night
            ),
            triple_swap_weekday=ov.triple_swap_weekday if ov else default.triple_swap_weekday,
            rollover_hour_utc=ov.rollover_hour_utc if ov else default.rollover_hour_utc,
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
    initial_sl: Decimal | None = None
    final_sl: Decimal | None = None
    initial_risk_usd: Decimal | None = None
    r_multiple: Decimal | None = None
    swap_usd: Decimal = Decimal("0.00")
    be_triggered_at: datetime | None = None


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
    avg_r: Decimal | None = None
    expectancy_r: Decimal | None = None
    sqn: Decimal | None = None
    payoff_ratio: Decimal | None = None
    total_swap_usd: Decimal = Decimal("0.00")
    skipped_risk_too_small_count: int = 0
    spread_blocked_count: int = 0
    exposure_pct: Decimal = Decimal("0.00")
    turnover_per_30d: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class ReconciliationReport:
    ok: bool
    initial_balance: Decimal
    expected_final_balance: Decimal
    actual_final_balance: Decimal
    delta: Decimal
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class DataIntegrityReport:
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


@dataclass(frozen=True)
class BenchmarkCurvePoint:
    time: datetime
    equity: Decimal


@dataclass(frozen=True)
class BuyAndHoldBenchmark:
    final_balance: Decimal
    return_pct: Decimal
    max_drawdown_pct: Decimal
    sharpe_ratio: Decimal
    exposure_pct: Decimal
    n_trades: int


@dataclass(frozen=True)
class RandomMonteCarloBenchmark:
    trials: int
    mean_return_pct: Decimal
    median_return_pct: Decimal
    p_random_beats_bh: Decimal
    strategy_skill_percentile: Decimal
    p05_equity_curve: list[BenchmarkCurvePoint]
    median_equity_curve: list[BenchmarkCurvePoint]
    p95_equity_curve: list[BenchmarkCurvePoint]


@dataclass(frozen=True)
class BenchmarkSuite:
    buy_and_hold: BuyAndHoldBenchmark
    random_monte_carlo: RandomMonteCarloBenchmark
    strategy_exposure_pct: Decimal
    turnover_per_30d: Decimal
    delta_vs_bh_pp: Decimal


@dataclass(frozen=True)
class CostSensitivityPoint:
    multiplier: Decimal
    effective_commission_bps: Decimal
    effective_spread_pips: Decimal
    return_pct: Decimal
    net_pnl_usd: Decimal
    sharpe_ratio: Decimal
    n_trades: int
    cost_drag_pp: Decimal


@dataclass(frozen=True)
class CostSensitivityReport:
    points: list[CostSensitivityPoint]
    cost_drag_pp_at_1x: Decimal
    breakeven_friction_multiplier: Decimal | None


@dataclass(frozen=True)
class PeriodMetrics:
    label: str
    start_utc: datetime
    end_utc: datetime
    bars_count: int
    return_pct: Decimal
    bh_return_pct: Decimal
    delta_vs_bh_pp: Decimal
    sharpe_ratio: Decimal
    max_drawdown_pct: Decimal
    n_trades: int
    exposure_pct: Decimal
    is_sharpe_ratio: Decimal | None = None


@dataclass(frozen=True)
class BootstrapCI:
    return_pct_low: Decimal
    return_pct_high: Decimal
    sharpe_low: Decimal
    sharpe_high: Decimal
    block_length: int
    n_resamples: int


@dataclass(frozen=True)
class PeriodStabilityReport:
    validation_mode: Literal["single", "is_oos_split", "train_val_test", "walk_forward"]
    embargo_bars: int
    periods: list[PeriodMetrics]
    overfitting_ratio: Decimal | None
    effective_trials_count: int
    deflated_sharpe_ratio: Decimal | None
    bootstrap_ci_95: BootstrapCI | None
    overfit_warning: bool


@dataclass(frozen=True)
class RepresentativePicks:
    winning_tp: int | None = None
    losing_sl: int | None = None
    signal_close: int | None = None


@dataclass(frozen=True)
class TradeChartContext:
    trade: SimulatedTrade
    bars: list[Bar]
    entry_bar_index: int
    exit_bar_index: int
    window_truncated: bool
    anchor_gap_bars: int


@dataclass(frozen=True)
class RunAnalysisBundle:
    run_id: str
    data_integrity: DataIntegrityReport | None = None
    benchmark_suite: BenchmarkSuite | None = None
    cost_sensitivity: CostSensitivityReport | None = None
    period_stability: PeriodStabilityReport | None = None


@dataclass(frozen=True)
class BacktestRun:
    id: str
    user_id: str
    strategy_id: str
    strategy_version_id: str
    template_key: str | None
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
    strategy_kind: str = "template"
    definition_sha256: str | None = None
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
    risk_config: RiskConfig | None = None
    execution_guards: ExecutionGuards | None = None
    validation_config: ValidationConfig | None = None
    symbol_spec: SymbolSpecOverride | None = None
    validation_mode: str = "single"
    warnings: list[str] = field(default_factory=list)
    data_integrity_passed: bool | None = None
    data_integrity: DataIntegrityReport | None = None
    representative_picks: RepresentativePicks | None = None
    is_metrics: RiskMetrics | None = None
    oos_metrics: RiskMetrics | None = None
    is_favorite: bool = False
    batch_id: str | None = None


@dataclass(frozen=True)
class BatchSymbolItem:
    symbol: str
    run_id: str
    asset_class: AssetClass
    spec_source: Literal["override", "default"]
    status: RunStatus
    error_message: str | None = None
    net_profit: Decimal | None = None
    return_pct: Decimal | None = None
    profit_factor: Decimal | None = None
    sharpe_ratio: Decimal | None = None
    max_drawdown_pct: Decimal | None = None
    win_rate_pct: Decimal | None = None
    expectancy_r: Decimal | None = None
    total_trades: int = 0
    passed: bool = False


@dataclass(frozen=True)
class NormalizedEquitySeries:
    symbol: str
    points: list[tuple[datetime, Decimal]] = field(default_factory=list)


@dataclass(frozen=True)
class BacktestBatchAggregate:
    total_symbols: int
    completed_symbols: int
    failed_symbols: int
    passed_symbols: int
    pass_rate_pct: Decimal
    median_profit_factor: Decimal | None
    mean_expectancy_r: Decimal | None
    mean_return_pct: Decimal | None
    worst_max_drawdown_pct: Decimal | None
    best_symbol: str | None
    worst_symbol: str | None
    symbol_curves: list[NormalizedEquitySeries] = field(default_factory=list)
    composite_curve: list[tuple[datetime, Decimal]] = field(default_factory=list)


@dataclass(frozen=True)
class BacktestBatch:
    id: str
    user_id: str
    strategy_id: str
    strategy_version_id: str
    strategy_name: str
    timeframe: str
    symbols: list[str]
    run_ids: dict[str, str]
    spec_sources: dict[str, Literal["override", "default"]]
    initial_balance: Decimal
    status: BatchStatus
    created_at: datetime
    updated_at: datetime
    start_date: datetime | None = None
    end_date: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None
    is_favorite: bool = False
    items: list[BatchSymbolItem] = field(default_factory=list)
    aggregate: BacktestBatchAggregate | None = None
