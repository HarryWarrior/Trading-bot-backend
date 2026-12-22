"""Empirical benchmark suite, cost sensitivity sweep, period stability & DSR."""

from __future__ import annotations

import math
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import numpy as np

from backtester_service.domain.metrics import compute_risk_metrics, compute_turnover_per_30d
from backtester_service.domain.models import (
    BacktestConfig,
    Bar,
    BenchmarkConfig,
    BenchmarkCurvePoint,
    BenchmarkSuite,
    BootstrapCI,
    BuyAndHoldBenchmark,
    CausalSignal,
    CostSensitivityPoint,
    CostSensitivityReport,
    PeriodMetrics,
    PeriodStabilityReport,
    RandomMonteCarloBenchmark,
    RiskMetrics,
    ValidationConfig,
)
from backtester_service.domain.simulator import SimulationResult, run_causal_simulation

_CENT = Decimal("0.01")
_DP4 = Decimal("0.0001")
_MASK64 = (1 << 64) - 1


class SplitMix64:
    """Deterministic 64-bit PRNG for Monte Carlo and block bootstrap resampling."""

    def __init__(self, seed: int) -> None:
        self._state = seed & _MASK64

    def next_u64(self) -> int:
        self._state = (self._state + 0x9E3779B97F4A7C15) & _MASK64
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
        return z ^ (z >> 31)

    def next_unit_float(self) -> float:
        return (self.next_u64() >> 11) / float(1 << 53)

    def next_int(self, upper_exclusive: int) -> int:
        if upper_exclusive <= 0:
            raise ValueError("upper_exclusive must be positive")
        return self.next_u64() % upper_exclusive


def _q(val: float, quant: str = "0.01") -> Decimal:
    if math.isnan(val) or math.isinf(val):
        return Decimal("0.00")
    return Decimal(str(round(val, 6))).quantize(Decimal(quant), rounding=ROUND_HALF_UP)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam rational approximation to standard normal inverse CDF for 0 < p < 1."""
    if p <= 0.0:
        return -8.0
    if p >= 1.0:
        return 8.0
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
            * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def _reference_lots(config: BacktestConfig, strategy_result: SimulationResult | None) -> Decimal:
    if strategy_result is not None and strategy_result.trades:
        return strategy_result.trades[0].volume_lots
    if config.risk_config is not None and config.risk_config.fixed_lots is not None:
        return config.risk_config.fixed_lots
    return Decimal("0.10")


def _compute_buy_and_hold(
    bars: list[Bar],
    config: BacktestConfig,
    ref_lots: Decimal,
    bars_per_year: int,
) -> BuyAndHoldBenchmark:
    if len(bars) < 2:
        return BuyAndHoldBenchmark(
            final_balance=config.initial_balance.quantize(_CENT),
            return_pct=Decimal("0.00"),
            max_drawdown_pct=Decimal("0.00"),
            sharpe_ratio=Decimal("0.00"),
            exposure_pct=Decimal("0.00"),
            n_trades=0,
        )
    bh_signals = [
        CausalSignal(
            bar_index=i,
            time=b.time,
            desired_side="BUY" if i == 0 else None,
            volume_lots=ref_lots,
        )
        for i, b in enumerate(bars)
    ]
    bh_cfg = replace(config, risk_config=None, execution_guards=None)
    bh_sim = run_causal_simulation(bars, bh_signals, bh_cfg)
    bh_metrics = compute_risk_metrics(
        config.initial_balance,
        bh_sim.equity_curve,
        bh_sim.trades,
        bars_per_year=bars_per_year,
        exposure_pct=bh_sim.exposure_pct,
    )
    ret_pct = (
        ((bh_sim.final_balance - config.initial_balance) / config.initial_balance) * Decimal("100")
        if config.initial_balance > 0
        else Decimal("0.00")
    ).quantize(_CENT, rounding=ROUND_HALF_UP)
    return BuyAndHoldBenchmark(
        final_balance=bh_sim.final_balance.quantize(_CENT),
        return_pct=ret_pct,
        max_drawdown_pct=bh_metrics.max_drawdown_pct,
        sharpe_ratio=bh_metrics.sharpe_ratio,
        exposure_pct=bh_sim.exposure_pct,
        n_trades=len(bh_sim.trades),
    )


def _downsample_indices(n: int, max_points: int = 500) -> list[int]:
    if n <= max_points:
        return list(range(n))
    return sorted({round(i * (n - 1) / (max_points - 1)) for i in range(max_points)})


def compute_benchmark_suite(
    *,
    bars: list[Bar],
    config: BacktestConfig,
    strategy_result: SimulationResult,
    strategy_metrics: RiskMetrics,
    benchmark_config: BenchmarkConfig,
    bars_per_year: int,
) -> BenchmarkSuite:
    ref_lots = _reference_lots(config, strategy_result)
    bh = (
        _compute_buy_and_hold(bars, config, ref_lots, bars_per_year)
        if benchmark_config.include_buy_and_hold
        else BuyAndHoldBenchmark(
            final_balance=config.initial_balance.quantize(_CENT),
            return_pct=Decimal("0.00"),
            max_drawdown_pct=Decimal("0.00"),
            sharpe_ratio=Decimal("0.00"),
            exposure_pct=Decimal("0.00"),
            n_trades=0,
        )
    )

    strat_return_pct = (
        (
            (strategy_result.final_balance - config.initial_balance)
            / config.initial_balance
            * Decimal("100")
        ).quantize(_CENT, rounding=ROUND_HALF_UP)
        if config.initial_balance > 0
        else Decimal("0.00")
    )
    delta_vs_bh_pp = (strat_return_pct - bh.return_pct).quantize(_CENT, rounding=ROUND_HALF_UP)
    turnover_30d = compute_turnover_per_30d(
        strategy_result.trades,
        strategy_result.equity_curve,
        bars_per_year=bars_per_year,
    )

    if not bars:
        mc = RandomMonteCarloBenchmark(
            trials=benchmark_config.random_trials,
            mean_return_pct=Decimal("0.00"),
            median_return_pct=Decimal("0.00"),
            p_random_beats_bh=Decimal("0.0000"),
            strategy_skill_percentile=Decimal("50.00"),
            p05_equity_curve=[],
            median_equity_curve=[],
            p95_equity_curve=[],
        )
        return BenchmarkSuite(
            buy_and_hold=bh,
            random_monte_carlo=mc,
            strategy_exposure_pct=strategy_result.exposure_pct,
            turnover_per_30d=turnover_30d,
            delta_vs_bh_pp=delta_vs_bh_pp,
        )

    spec = config.resolved_spec()
    half_spread = float(Decimal(config.spread_points) * spec.point / Decimal("2"))
    slippage = float(Decimal(config.slippage_points) * spec.point)
    half_comm = float(config.commission_per_lot * ref_lots / Decimal("2"))
    notional_mult = float(ref_lots * spec.contract_size)
    init_bal = float(config.initial_balance)

    opens = [float(b.open) for b in bars]
    closes = [float(b.close) for b in bars]
    n_bars = len(bars)
    sample_idx = _downsample_indices(n_bars, max_points=500)
    idx_to_slot = {bar_idx: slot for slot, bar_idx in enumerate(sample_idx)}

    trials = max(1, benchmark_config.random_trials)
    seed_base = benchmark_config.random_seed_base
    trial_returns: list[float] = []
    curve_matrix: list[list[float]] = [[] for _ in sample_idx]

    for trial_i in range(trials):
        rng = SplitMix64(seed_base + trial_i)
        bal = init_bal
        pos_side = 0  # 0 flat, 1 BUY, -1 SELL
        entry_px = 0.0
        pending_action = 0  # 0 none, 1 BUY, -1 SELL, 2 close

        for i in range(n_bars):
            o = opens[i]
            c = closes[i]
            if pending_action == 2 and pos_side != 0:
                exit_px = (
                    o - half_spread - slippage if pos_side == 1 else o + half_spread + slippage
                )
                gross = (exit_px - entry_px) * pos_side * notional_mult
                bal += gross - half_comm
                pos_side = 0
            elif pending_action in (1, -1):
                if pos_side != 0 and pos_side != pending_action:
                    exit_px = (
                        o - half_spread - slippage if pos_side == 1 else o + half_spread + slippage
                    )
                    gross = (exit_px - entry_px) * pos_side * notional_mult
                    bal += gross - half_comm
                    pos_side = 0
                if pos_side == 0:
                    entry_px = (
                        o + half_spread + slippage
                        if pending_action == 1
                        else o - half_spread - slippage
                    )
                    bal -= half_comm
                    pos_side = pending_action

            if i == n_bars - 1 and pos_side != 0:
                exit_px = c - half_spread if pos_side == 1 else c + half_spread
                gross = (exit_px - entry_px) * pos_side * notional_mult
                bal += gross - half_comm
                pos_side = 0

            unrealized = ((c - entry_px) * pos_side * notional_mult) if pos_side != 0 else 0.0
            eq = bal + unrealized
            slot = idx_to_slot.get(i)
            if slot is not None:
                curve_matrix[slot].append(eq)

            u = rng.next_unit_float()
            if pos_side == 0:
                if u < 0.05:
                    pending_action = 1
                elif u < 0.10:
                    pending_action = -1
                else:
                    pending_action = 0
            else:
                if u < 0.05:
                    pending_action = 2
                else:
                    pending_action = 0

        ret_pct = ((bal - init_bal) / init_bal) * 100.0 if init_bal > 0 else 0.0
        trial_returns.append(ret_pct)

    p05_curve: list[BenchmarkCurvePoint] = []
    med_curve: list[BenchmarkCurvePoint] = []
    p95_curve: list[BenchmarkCurvePoint] = []
    for slot, bar_idx in enumerate(sample_idx):
        arr = np.array(curve_matrix[slot], dtype=float)
        q05, q50, q95 = np.percentile(arr, [5, 50, 95])
        ts = bars[bar_idx].time
        p05_curve.append(BenchmarkCurvePoint(time=ts, equity=_q(float(q05))))
        med_curve.append(BenchmarkCurvePoint(time=ts, equity=_q(float(q50))))
        p95_curve.append(BenchmarkCurvePoint(time=ts, equity=_q(float(q95))))

    bh_ret_f = float(bh.return_pct)
    strat_ret_f = float(strat_return_pct)
    p_beats_bh = sum(1 for r in trial_returns if r > bh_ret_f) / trials
    skill_pct = (sum(1 for r in trial_returns if r <= strat_ret_f) / trials) * 100.0

    mc = RandomMonteCarloBenchmark(
        trials=trials,
        mean_return_pct=_q(float(np.mean(trial_returns))),
        median_return_pct=_q(float(np.median(trial_returns))),
        p_random_beats_bh=_q(p_beats_bh, quant="0.0001"),
        strategy_skill_percentile=_q(skill_pct),
        p05_equity_curve=p05_curve,
        median_equity_curve=med_curve,
        p95_equity_curve=p95_curve,
    )
    return BenchmarkSuite(
        buy_and_hold=bh,
        random_monte_carlo=mc,
        strategy_exposure_pct=strategy_result.exposure_pct,
        turnover_per_30d=turnover_30d,
        delta_vs_bh_pp=delta_vs_bh_pp,
    )


def compute_cost_sensitivity(
    *,
    bars: list[Bar],
    signals: list[CausalSignal],
    config: BacktestConfig,
    multipliers: tuple[Decimal, ...],
    bars_per_year: int,
) -> CostSensitivityReport:
    if not bars:
        return CostSensitivityReport(
            points=[],
            cost_drag_pp_at_1x=Decimal("0.00"),
            breakeven_friction_multiplier=None,
        )

    spec = config.resolved_spec()
    ref_price = bars[0].close
    notional_per_lot = ref_price * spec.contract_size

    def _run_mult(mult: Decimal) -> tuple[CostSensitivityPoint, Decimal]:
        scaled_spread = int(
            (Decimal(config.spread_points) * mult).to_integral_value(rounding=ROUND_HALF_UP)
        )
        scaled_slip = int(
            (Decimal(config.slippage_points) * mult).to_integral_value(rounding=ROUND_HALF_UP)
        )
        scaled_comm = (config.commission_per_lot * mult).quantize(_CENT, rounding=ROUND_HALF_UP)
        m_cfg = replace(
            config,
            spread_points=scaled_spread,
            slippage_points=scaled_slip,
            commission_per_lot=scaled_comm,
            apply_spread_guards_at_base_spread=True,
            spread_multiplier=mult,
            base_spread_points=config.spread_points,
        )
        sim = run_causal_simulation(bars, signals, m_cfg)
        metrics = compute_risk_metrics(
            config.initial_balance,
            sim.equity_curve,
            sim.trades,
            bars_per_year=bars_per_year,
            total_swap_usd=sim.total_swap_usd,
            skipped_risk_too_small_count=sim.skipped_risk_too_small_count,
            spread_blocked_count=sim.spread_blocked_count,
            exposure_pct=sim.exposure_pct,
        )
        net_pnl = (sim.final_balance - config.initial_balance).quantize(_CENT)
        ret_pct = (
            (net_pnl / config.initial_balance * Decimal("100")).quantize(
                _CENT, rounding=ROUND_HALF_UP
            )
            if config.initial_balance > 0
            else Decimal("0.00")
        )
        avg_px = (
            sum((t.entry_price for t in sim.trades), Decimal("0")) / Decimal(len(sim.trades))
            if sim.trades
            else ref_price
        )
        denom = (
            avg_px * spec.contract_size
            if avg_px > 0 and spec.contract_size > 0
            else notional_per_lot
        )
        comm_bps = (
            (scaled_comm / denom) * Decimal("10_000") if denom > 0 else Decimal("0.00")
        ).quantize(_CENT, rounding=ROUND_HALF_UP)
        spread_pips = (
            (Decimal(config.spread_points) * spec.tick_size * mult) / spec.pip_size
            if spec.pip_size > 0
            else Decimal("0.00")
        ).quantize(_CENT, rounding=ROUND_HALF_UP)
        pt = CostSensitivityPoint(
            multiplier=mult,
            effective_commission_bps=comm_bps,
            effective_spread_pips=spread_pips,
            return_pct=ret_pct,
            net_pnl_usd=net_pnl,
            sharpe_ratio=metrics.sharpe_ratio,
            n_trades=len(sim.trades),
            cost_drag_pp=Decimal("0.00"),
        )
        return pt, ret_pct

    ordered_mults = tuple(multipliers) if multipliers else (Decimal("0"), Decimal("1.0"))
    raw_results: list[CostSensitivityPoint] = []
    zero_ret: Decimal | None = None
    ret_at_1x: Decimal | None = None

    for mult in ordered_mults:
        pt, ret_pct = _run_mult(mult)
        if mult == Decimal("0"):
            zero_ret = ret_pct
        if mult == Decimal("1.0"):
            ret_at_1x = ret_pct
        raw_results.append(pt)

    if zero_ret is None:
        _, zero_ret = _run_mult(Decimal("0"))

    points: list[CostSensitivityPoint] = [
        replace(pt, cost_drag_pp=(zero_ret - pt.return_pct).quantize(_CENT, rounding=ROUND_HALF_UP))
        for pt in raw_results
    ]
    if ret_at_1x is None:
        _, ret_at_1x = _run_mult(Decimal("1.0"))
    cost_drag_1x = (zero_ret - ret_at_1x).quantize(_CENT, rounding=ROUND_HALF_UP)

    breakeven: Decimal | None = None
    if points:
        if points[0].return_pct <= Decimal("0"):
            breakeven = Decimal("0.00")
        else:
            for a, b in zip(points, points[1:]):
                if a.return_pct > Decimal("0") >= b.return_pct:
                    denom = a.return_pct - b.return_pct
                    if denom != 0:
                        frac = a.return_pct / denom
                        be_val = a.multiplier + frac * (b.multiplier - a.multiplier)
                        breakeven = be_val.quantize(_CENT, rounding=ROUND_HALF_UP)
                    break

    return CostSensitivityReport(
        points=points,
        cost_drag_pp_at_1x=cost_drag_1x,
        breakeven_friction_multiplier=breakeven,
    )


def _slice_signals(signals: list[CausalSignal], start: int, end: int) -> list[CausalSignal]:
    return [replace(s, bar_index=idx) for idx, s in enumerate(signals[start:end])]


def _evaluate_period(
    *,
    label: str,
    bars: list[Bar],
    signals: list[CausalSignal],
    config: BacktestConfig,
    bars_per_year: int,
    is_sharpe_ratio: Decimal | None = None,
) -> tuple[PeriodMetrics, RiskMetrics, SimulationResult]:
    sim = run_causal_simulation(bars, signals, config)
    metrics = compute_risk_metrics(
        config.initial_balance,
        sim.equity_curve,
        sim.trades,
        bars_per_year=bars_per_year,
        total_swap_usd=sim.total_swap_usd,
        skipped_risk_too_small_count=sim.skipped_risk_too_small_count,
        spread_blocked_count=sim.spread_blocked_count,
        exposure_pct=sim.exposure_pct,
    )
    ret_pct = (
        (
            (sim.final_balance - config.initial_balance) / config.initial_balance * Decimal("100")
        ).quantize(_CENT, rounding=ROUND_HALF_UP)
        if config.initial_balance > 0
        else Decimal("0.00")
    )
    bh = _compute_buy_and_hold(bars, config, _reference_lots(config, sim), bars_per_year)
    pm = PeriodMetrics(
        label=label,
        start_utc=bars[0].time,
        end_utc=bars[-1].time,
        bars_count=len(bars),
        return_pct=ret_pct,
        bh_return_pct=bh.return_pct,
        delta_vs_bh_pp=(ret_pct - bh.return_pct).quantize(_CENT, rounding=ROUND_HALF_UP),
        sharpe_ratio=metrics.sharpe_ratio,
        max_drawdown_pct=metrics.max_drawdown_pct,
        n_trades=len(sim.trades),
        exposure_pct=sim.exposure_pct,
        is_sharpe_ratio=is_sharpe_ratio,
    )
    return pm, metrics, sim


def _compute_dsr(
    sim: SimulationResult,
    *,
    effective_trials: int,
    period_sharpes_annualized: list[float],
    bars_per_year: int,
) -> Decimal | None:
    if len(sim.equity_curve) < 3:
        return None
    arr = np.array([float(pt.equity) for pt in sim.equity_curve], dtype=float)
    prev = arr[:-1]
    safe_prev = np.where(prev > 0, prev, 1.0)
    returns = (arr[1:] - prev) / safe_prev
    if returns.size < 3:
        return None
    std = float(np.std(returns, ddof=1))
    if std <= 0:
        return None
    mean_r = float(np.mean(returns))
    sr = mean_r / std
    z = (returns - mean_r) / std
    skew = float(np.mean(z**3))
    kurt = float(np.mean(z**4))

    if effective_trials <= 1:
        sr_0 = 0.0
    else:
        ann = math.sqrt(max(bars_per_year, 1))
        per_bar_sharpes = [s / ann for s in period_sharpes_annualized]
        v_sr = (
            float(np.var(per_bar_sharpes, ddof=1))
            if len(per_bar_sharpes) >= 2
            else (1.0 / max(returns.size, 2))
        )
        v_sr = max(v_sr, 1.0 / max(returns.size, 2))
        gamma = 0.5772156649015329
        p1 = max(1e-9, min(1.0 - 1e-9, 1.0 - 1.0 / effective_trials))
        p2 = max(1e-9, min(1.0 - 1e-9, 1.0 - 1.0 / (effective_trials * math.e)))
        sr_0 = math.sqrt(v_sr) * ((1.0 - gamma) * _norm_ppf(p1) + gamma * _norm_ppf(p2))

    denom_sq = (1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr**2)) / max(returns.size - 1, 1)
    if denom_sq <= 0:
        return None
    dsr = _norm_cdf((sr - sr_0) / math.sqrt(denom_sq))
    return _q(max(0.0, min(1.0, dsr)), quant="0.0001")


def _compute_bootstrap_ci(
    sim: SimulationResult,
    *,
    bootstrap_blocks: int,
    seed: int,
    bars_per_year: int,
) -> BootstrapCI | None:
    if len(sim.equity_curve) < 4:
        return None
    arr = np.array([float(pt.equity) for pt in sim.equity_curve], dtype=float)
    prev = arr[:-1]
    safe_prev = np.where(prev > 0, prev, 1.0)
    returns = (arr[1:] - prev) / safe_prev
    n = len(returns)
    if n < 2:
        return None
    block_len = max(2, n // max(2, bootstrap_blocks))
    n_resamples = 200
    rng = SplitMix64(seed)
    ann_factor = math.sqrt(max(bars_per_year, 1))

    boot_returns: list[float] = []
    boot_sharpes: list[float] = []
    for _ in range(n_resamples):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.next_int(n)
            for offset in range(block_len):
                sample.append(float(returns[(start + offset) % n]))
                if len(sample) >= n:
                    break
        s_arr = np.array(sample, dtype=float)
        total_ret = (float(np.prod(1.0 + s_arr)) - 1.0) * 100.0
        std = float(np.std(s_arr, ddof=1)) if s_arr.size > 1 else 0.0
        sh = (float(np.mean(s_arr)) / std) * ann_factor if std > 0 else 0.0
        boot_returns.append(total_ret)
        boot_sharpes.append(sh)

    r_low, r_high = np.percentile(boot_returns, [2.5, 97.5])
    s_low, s_high = np.percentile(boot_sharpes, [2.5, 97.5])
    return BootstrapCI(
        return_pct_low=_q(float(r_low)),
        return_pct_high=_q(float(r_high)),
        sharpe_low=_q(float(s_low)),
        sharpe_high=_q(float(s_high)),
        block_length=block_len,
        n_resamples=n_resamples,
    )


def compute_period_stability(
    *,
    bars: list[Bar],
    signals: list[CausalSignal],
    config: BacktestConfig,
    validation_config: ValidationConfig,
    bars_per_year: int,
) -> tuple[PeriodStabilityReport, RiskMetrics | None, RiskMetrics | None]:
    mode = validation_config.validation_mode
    embargo = max(0, validation_config.embargo_bars)
    n = len(bars)
    eff_trials = validation_config.effective_trials_count or 1

    if n < 4:
        return (
            PeriodStabilityReport(
                validation_mode=mode,
                embargo_bars=embargo,
                periods=[],
                overfitting_ratio=None,
                effective_trials_count=eff_trials,
                deflated_sharpe_ratio=None,
                bootstrap_ci_95=None,
                overfit_warning=False,
            ),
            None,
            None,
        )

    full_sim = run_causal_simulation(bars, signals, config)
    periods: list[PeriodMetrics] = []
    is_metrics: RiskMetrics | None = None
    oos_metrics: RiskMetrics | None = None
    overfitting_ratio: Decimal | None = None
    overfit_warning = False

    if mode == "single":
        pm, _, _ = _evaluate_period(
            label="FULL",
            bars=bars,
            signals=signals,
            config=config,
            bars_per_year=bars_per_year,
        )
        periods.append(pm)

    elif mode == "is_oos_split":
        split_idx = max(
            2, min(n - 2, int(Decimal(n) * (Decimal("1") - validation_config.oos_ratio)))
        )
        oos_start = split_idx + embargo
        is_pm, is_metrics, _ = _evaluate_period(
            label="IS",
            bars=bars[:split_idx],
            signals=_slice_signals(signals, 0, split_idx),
            config=config,
            bars_per_year=bars_per_year,
        )
        periods.append(is_pm)
        if oos_start < n - 1:
            oos_pm, oos_metrics, _ = _evaluate_period(
                label="OOS",
                bars=bars[oos_start:],
                signals=_slice_signals(signals, oos_start, n),
                config=config,
                bars_per_year=bars_per_year,
                is_sharpe_ratio=is_pm.sharpe_ratio,
            )
            periods.append(oos_pm)
            if oos_pm.sharpe_ratio > Decimal("0"):
                overfitting_ratio = (is_pm.sharpe_ratio / oos_pm.sharpe_ratio).quantize(
                    _DP4, rounding=ROUND_HALF_UP
                )
            elif is_pm.sharpe_ratio > Decimal("0"):
                overfit_warning = True

    elif mode == "train_val_test":
        train_ratio = max(
            Decimal("0.10"),
            Decimal("1") - validation_config.val_ratio - validation_config.oos_ratio,
        )
        train_end = max(2, int(Decimal(n) * train_ratio))
        val_start = train_end + embargo
        val_len = max(2, int(Decimal(n) * validation_config.val_ratio))
        val_end = min(n - 2, val_start + val_len)
        test_start = val_end + embargo

        train_pm, is_metrics, _ = _evaluate_period(
            label="TRAIN",
            bars=bars[:train_end],
            signals=_slice_signals(signals, 0, train_end),
            config=config,
            bars_per_year=bars_per_year,
        )
        periods.append(train_pm)
        if val_start < val_end:
            val_pm, _, _ = _evaluate_period(
                label="VAL",
                bars=bars[val_start:val_end],
                signals=_slice_signals(signals, val_start, val_end),
                config=config,
                bars_per_year=bars_per_year,
                is_sharpe_ratio=train_pm.sharpe_ratio,
            )
            periods.append(val_pm)
        if test_start < n - 1:
            test_pm, oos_metrics, _ = _evaluate_period(
                label="TEST",
                bars=bars[test_start:],
                signals=_slice_signals(signals, test_start, n),
                config=config,
                bars_per_year=bars_per_year,
                is_sharpe_ratio=train_pm.sharpe_ratio,
            )
            periods.append(test_pm)
            if test_pm.sharpe_ratio > Decimal("0"):
                overfitting_ratio = (train_pm.sharpe_ratio / test_pm.sharpe_ratio).quantize(
                    _DP4, rounding=ROUND_HALF_UP
                )
            elif train_pm.sharpe_ratio > Decimal("0"):
                overfit_warning = True

    else:  # walk_forward
        folds = max(2, validation_config.walk_forward_folds)
        chunk = max(2, n // (folds + 1))
        is_sharpes: list[Decimal] = []
        oos_sharpes: list[Decimal] = []
        for f_idx in range(1, folds + 1):
            oos_start = f_idx * chunk
            oos_end = n if f_idx == folds else min(n, (f_idx + 1) * chunk)
            if oos_start >= n - 1 or oos_end - oos_start < 2:
                continue
            is_end = max(2, oos_start - embargo)
            is_pm, _, _ = _evaluate_period(
                label=f"IS_{f_idx}",
                bars=bars[:is_end],
                signals=_slice_signals(signals, 0, is_end),
                config=config,
                bars_per_year=bars_per_year,
            )
            oos_pm, _, _ = _evaluate_period(
                label=f"FOLD_{f_idx}",
                bars=bars[oos_start:oos_end],
                signals=_slice_signals(signals, oos_start, oos_end),
                config=config,
                bars_per_year=bars_per_year,
                is_sharpe_ratio=is_pm.sharpe_ratio,
            )
            periods.append(oos_pm)
            is_sharpes.append(is_pm.sharpe_ratio)
            oos_sharpes.append(oos_pm.sharpe_ratio)

        if is_sharpes and oos_sharpes:
            mean_is = sum(is_sharpes, Decimal("0")) / Decimal(len(is_sharpes))
            mean_oos = sum(oos_sharpes, Decimal("0")) / Decimal(len(oos_sharpes))
            if mean_oos > Decimal("0"):
                overfitting_ratio = (mean_is / mean_oos).quantize(_DP4, rounding=ROUND_HALF_UP)
            elif mean_is > Decimal("0"):
                overfit_warning = True

    dsr = _compute_dsr(
        full_sim,
        effective_trials=eff_trials,
        period_sharpes_annualized=[float(p.sharpe_ratio) for p in periods],
        bars_per_year=bars_per_year,
    )
    boot_ci = (
        _compute_bootstrap_ci(
            full_sim,
            bootstrap_blocks=validation_config.bootstrap_blocks,
            seed=validation_config.benchmark_config.random_seed_base + 777,
            bars_per_year=bars_per_year,
        )
        if validation_config.bootstrap_blocks is not None
        else None
    )

    if overfitting_ratio is not None and overfitting_ratio > Decimal("2.0"):
        overfit_warning = True
    if dsr is not None and dsr < Decimal("0.50") and eff_trials > 1:
        overfit_warning = True

    return (
        PeriodStabilityReport(
            validation_mode=mode,
            embargo_bars=embargo,
            periods=periods,
            overfitting_ratio=overfitting_ratio,
            effective_trials_count=eff_trials,
            deflated_sharpe_ratio=dsr,
            bootstrap_ci_95=boot_ci,
            overfit_warning=overfit_warning,
        ),
        is_metrics,
        oos_metrics,
    )
