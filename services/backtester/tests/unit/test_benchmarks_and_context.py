"""Unit tests for empirical benchmarks, cost sensitivity, period stability (DSR), and lazy trade context."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backtester_service.domain.benchmarks import (
    SplitMix64,
    compute_benchmark_suite,
    compute_cost_sensitivity,
    compute_period_stability,
)
from backtester_service.domain.context import build_trade_chart_context
from backtester_service.domain.metrics import compute_risk_metrics
from backtester_service.domain.models import (
    BacktestConfig,
    Bar,
    BenchmarkConfig,
    CausalSignal,
    ExecutionGuards,
    RiskConfig,
    SimulatedTrade,
    ValidationConfig,
)
from backtester_service.domain.simulator import run_causal_simulation

T0 = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)


def _trending_bars(count: int, step_up: str = "0.0002") -> list[Bar]:
    bars: list[Bar] = []
    price = Decimal("1.1000")
    step = Decimal(step_up)
    for i in range(count):
        # Small wave up & down so both buys and SLs/TPs can occur realistically
        delta = step if i % 5 != 3 else -step
        o = price
        c = price + delta
        hi = max(o, c) + Decimal("0.0005")
        lo = min(o, c) - Decimal("0.0005")
        bars.append(
            Bar(
                time=T0 + timedelta(hours=i),
                open=o,
                high=hi,
                low=lo,
                close=c,
                volume=100 + i,
                spread_points=10,
            )
        )
        price = c
    return bars


def _periodic_buy_signals(bars: list[Bar], every: int = 12) -> list[CausalSignal]:
    return [
        CausalSignal(
            bar_index=i,
            time=b.time,
            desired_side="BUY" if i % every == 0 else None,
            volume_lots=Decimal("0.10"),
            sl_distance=Decimal("0.0020"),
            tp_distance=Decimal("0.0040"),
        )
        for i, b in enumerate(bars)
    ]


def test_splitmix64_determinism():
    a = SplitMix64(1000)
    b = SplitMix64(1000)
    c = SplitMix64(1001)
    seq_a = [a.next_u64() for _ in range(10)]
    seq_b = [b.next_u64() for _ in range(10)]
    seq_c = [c.next_u64() for _ in range(10)]
    assert seq_a == seq_b
    assert seq_a != seq_c
    assert all(0.0 <= a.next_unit_float() < 1.0 for _ in range(50))


def test_benchmark_suite_downsamples_and_computes_percentiles():
    bars = _trending_bars(620)
    signals = _periodic_buy_signals(bars, every=20)
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=10,
        slippage_points=1,
        commission_per_lot=Decimal("7.00"),
    )
    sim = run_causal_simulation(bars, signals, cfg)
    metrics = compute_risk_metrics(
        cfg.initial_balance,
        sim.equity_curve,
        sim.trades,
        bars_per_year=252 * 24,
        exposure_pct=sim.exposure_pct,
    )
    suite = compute_benchmark_suite(
        bars=bars,
        config=cfg,
        strategy_result=sim,
        strategy_metrics=metrics,
        benchmark_config=BenchmarkConfig(
            include_buy_and_hold=True,
            random_trials=200,
            random_seed_base=1000,
        ),
        bars_per_year=252 * 24,
    )

    assert suite.buy_and_hold.n_trades == 1
    assert suite.buy_and_hold.return_pct > Decimal("0")
    assert suite.random_monte_carlo.trials == 200
    assert len(suite.random_monte_carlo.p05_equity_curve) <= 500
    assert len(suite.random_monte_carlo.median_equity_curve) == len(
        suite.random_monte_carlo.p05_equity_curve
    )
    assert len(suite.random_monte_carlo.p95_equity_curve) == len(
        suite.random_monte_carlo.p05_equity_curve
    )
    for p05, p50, p95 in zip(
        suite.random_monte_carlo.p05_equity_curve,
        suite.random_monte_carlo.median_equity_curve,
        suite.random_monte_carlo.p95_equity_curve,
        strict=True,
    ):
        assert p05.equity <= p50.equity <= p95.equity
    assert Decimal("0") <= suite.random_monte_carlo.p_random_beats_bh <= Decimal("1")
    assert Decimal("0") <= suite.random_monte_carlo.strategy_skill_percentile <= Decimal("100")


def test_cost_sensitivity_preserves_base_spread_guards_and_finds_breakeven():
    bars = _trending_bars(120, step_up="0.0001")
    signals = _periodic_buy_signals(bars, every=10)
    # max_spread_pips=1.5 passes at 1.0x (1.0 pip) but would fail at 2.0x/3.0x if not guarded at base spread
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=10,
        slippage_points=2,
        commission_per_lot=Decimal("25.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.10"),
        ),
        execution_guards=ExecutionGuards(
            max_spread_pips=Decimal("1.5"),
            max_spread_to_sl_ratio=Decimal("0.15"),
        ),
    )
    report = compute_cost_sensitivity(
        bars=bars,
        signals=signals,
        config=cfg,
        multipliers=(Decimal("0"), Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), Decimal("3.0")),
        bars_per_year=252 * 24,
    )
    assert len(report.points) == 5
    # Entry count is NOT wiped out at 2x / 3x because spread guards evaluate at 1.0x base spread
    assert report.points[3].n_trades == report.points[1].n_trades
    assert report.points[4].n_trades == report.points[1].n_trades
    # Higher multipliers increase cost drag
    assert report.points[0].cost_drag_pp == Decimal("0.00")
    assert report.points[4].cost_drag_pp > report.points[1].cost_drag_pp
    assert report.cost_drag_pp_at_1x == report.points[1].cost_drag_pp


def test_period_stability_is_oos_train_val_test_walk_forward_dsr_and_bootstrap():
    bars = _trending_bars(240)
    signals = _periodic_buy_signals(bars, every=15)
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=10,
        slippage_points=1,
        commission_per_lot=Decimal("7.00"),
    )

    # 1. IS/OOS split drops embargo_bars cleanly
    val_isoos = ValidationConfig(
        validation_mode="is_oos_split",
        oos_ratio=Decimal("0.30"),
        embargo_bars=24,
        bootstrap_blocks=8,
        effective_trials_count=3,
    )
    report_isoos, is_m, oos_m = compute_period_stability(
        bars=bars,
        signals=signals,
        config=cfg,
        validation_config=val_isoos,
        bars_per_year=252 * 24,
    )
    assert report_isoos.validation_mode == "is_oos_split"
    assert report_isoos.embargo_bars == 24
    assert len(report_isoos.periods) == 2
    assert report_isoos.periods[0].bars_count == 168  # 70% of 240
    assert report_isoos.periods[1].bars_count == 48  # 240 - 168 - 24 embargo
    assert report_isoos.periods[1].start_utc == bars[168 + 24].time
    assert is_m is not None and oos_m is not None
    assert report_isoos.effective_trials_count == 3
    assert report_isoos.deflated_sharpe_ratio is not None
    assert Decimal("0") <= report_isoos.deflated_sharpe_ratio <= Decimal("1")
    assert report_isoos.bootstrap_ci_95 is not None
    assert (
        report_isoos.bootstrap_ci_95.return_pct_low <= report_isoos.bootstrap_ci_95.return_pct_high
    )

    # 2. train_val_test
    val_tvt = ValidationConfig(
        validation_mode="train_val_test",
        val_ratio=Decimal("0.15"),
        oos_ratio=Decimal("0.30"),
        embargo_bars=10,
    )
    report_tvt, _, _ = compute_period_stability(
        bars=bars, signals=signals, config=cfg, validation_config=val_tvt, bars_per_year=252 * 24
    )
    assert [p.label for p in report_tvt.periods] == ["TRAIN", "VAL", "TEST"]

    # 3. walk_forward
    val_wf = ValidationConfig(
        validation_mode="walk_forward",
        walk_forward_folds=4,
        embargo_bars=6,
    )
    report_wf, _, _ = compute_period_stability(
        bars=bars, signals=signals, config=cfg, validation_config=val_wf, bars_per_year=252 * 24
    )
    assert len(report_wf.periods) == 4
    assert all(p.is_sharpe_ratio is not None for p in report_wf.periods)


def test_build_trade_chart_context_contiguous_and_two_anchor_truncation():
    bars = _trending_bars(500)

    # Short trade (10 bars): contiguous slice, no truncation
    short_trade = SimulatedTrade(
        trade_number=1,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        entry_time=bars[100].time,
        entry_price=bars[100].open,
        exit_time=bars[110].time,
        exit_price=bars[110].close,
        sl=Decimal("1.0950"),
        tp=Decimal("1.1150"),
        exit_reason="TP",
        gross_pnl=Decimal("40.00"),
        commission=Decimal("0.70"),
        net_pnl=Decimal("39.30"),
    )
    ctx_short = build_trade_chart_context(bars, short_trade, bars_before=60, bars_after=30)
    assert ctx_short.window_truncated is False
    assert ctx_short.anchor_gap_bars == 0
    assert len(ctx_short.bars) == 101  # 60 + 11 + 30
    assert ctx_short.bars[ctx_short.entry_bar_index].time == short_trade.entry_time
    assert ctx_short.bars[ctx_short.exit_bar_index].time == short_trade.exit_time

    # Ultra-long swing trade (300 bars): two-anchor truncation capped at 200 bars
    long_trade = SimulatedTrade(
        trade_number=2,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        entry_time=bars[80].time,
        entry_price=bars[80].open,
        exit_time=bars[380].time,
        exit_price=bars[380].close,
        sl=Decimal("1.0950"),
        tp=Decimal("1.1250"),
        exit_reason="TP",
        gross_pnl=Decimal("120.00"),
        commission=Decimal("0.70"),
        net_pnl=Decimal("119.30"),
    )
    ctx_long = build_trade_chart_context(bars, long_trade, bars_before=60, bars_after=30)
    assert ctx_long.window_truncated is True
    assert len(ctx_long.bars) == 200
    assert ctx_long.anchor_gap_bars > 0
    assert ctx_long.bars[ctx_long.entry_bar_index].time == long_trade.entry_time
    assert ctx_long.bars[ctx_long.exit_bar_index].time == long_trade.exit_time
