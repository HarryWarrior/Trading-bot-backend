"""Unit tests for Spec 010 simulator rigor: BE/trail causality, sizing, guards, swaps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backtester_service.domain.models import (
    BacktestConfig,
    Bar,
    CausalSignal,
    ExecutionGuards,
    RiskConfig,
    SymbolSpecOverride,
)
from backtester_service.domain.reconcile import reconcile_backtest_accounting
from backtester_service.domain.simulator import run_causal_simulation


def _bar(ts: datetime, o: str, h: str, lo: str, c: str, spread_points: int = 0) -> Bar:
    return Bar(
        time=ts,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=100,
        spread_points=spread_points,
    )


def test_zero_intrabar_lookahead_hits_initial_sl_even_when_bar_also_reaches_be_trigger():
    t0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    bars = [
        _bar(t0, "1.1000", "1.1010", "1.0990", "1.1005"),
        # Bar 1: enters BUY at 1.1000. Initial SL = 1.0980 (-20 pips). TP = 1.1060 (+60 pips = 3R).
        # Bar 1 high = 1.1030 (+1.5R -> crosses be_trigger_r=1.0), low = 1.0975 (hits initial SL!).
        # Must close at initial SL (1.0980), NEVER at BE (1.1001).
        _bar(t0 + timedelta(hours=1), "1.1000", "1.1030", "1.0975", "1.1020"),
    ]
    signals = [
        CausalSignal(
            bar_index=0, time=bars[0].time, desired_side="BUY", volume_lots=Decimal("0.10")
        ),
        CausalSignal(
            bar_index=1, time=bars[1].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("3.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.10"),
            be_trigger_r=Decimal("1.0"),
            be_offset_pips=Decimal("1"),
            trail_mode="none",
        ),
    )
    res = run_causal_simulation(bars, signals, cfg)
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.exit_reason == "SL"
    assert t.exit_price == Decimal("1.09800")
    assert t.initial_sl == Decimal("1.09800")
    assert t.final_sl == Decimal("1.09800")
    assert t.be_triggered_at is None
    assert t.r_multiple == Decimal("-1.0000")


def test_break_even_and_monotonic_trail_activate_strictly_on_next_bar():
    t0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    bars = [
        _bar(t0, "1.1000", "1.1010", "1.0990", "1.1005"),
        # Bar 1: enters BUY at 1.1000, SL=1.0980 (-20 pips), TP=1.1080 (+80 pips).
        # Bar 1 rises cleanly to 1.1025 (+1.25R) without touching SL 1.0980 -> latches BE (1.1001) at bar 1 close!
        _bar(t0 + timedelta(hours=1), "1.1000", "1.1025", "1.0995", "1.1022"),
        # Bar 2: dips to 1.0999 -> hits BE SL at 1.10010!
        _bar(t0 + timedelta(hours=2), "1.1022", "1.1025", "1.0999", "1.1005"),
    ]
    signals = [
        CausalSignal(
            bar_index=i,
            time=b.time,
            desired_side="BUY" if i == 0 else None,
            volume_lots=Decimal("0.10"),
        )
        for i, b in enumerate(bars)
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("4.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.10"),
            be_trigger_r=Decimal("1.0"),
            be_offset_pips=Decimal("1"),
            trail_mode="none",
        ),
    )
    res = run_causal_simulation(bars, signals, cfg)
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.exit_reason == "SL"
    assert t.initial_sl == Decimal("1.09800")
    assert t.final_sl == Decimal("1.10010")
    assert t.exit_price == Decimal("1.10010")
    assert t.be_triggered_at == bars[1].time
    assert t.net_pnl == Decimal("1.00")


def test_risk_sizing_floors_to_lot_step_and_skips_below_min_lot():
    t0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    bars = [
        _bar(t0, "1.1000", "1.1010", "1.0990", "1.1005"),
        _bar(t0 + timedelta(hours=1), "1.1005", "1.1030", "1.1000", "1.1025"),
        _bar(t0 + timedelta(hours=2), "1.1025", "1.1050", "1.1020", "1.1045"),
    ]
    signals = [
        CausalSignal(
            bar_index=0, time=bars[0].time, desired_side="BUY", volume_lots=Decimal("0.10")
        ),
        CausalSignal(
            bar_index=1, time=bars[1].time, desired_side="BUY", volume_lots=Decimal("0.10")
        ),
        CausalSignal(
            bar_index=2, time=bars[2].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
    ]
    # Balance=100, risk_pct=1% -> $1 risk. SL=20 pips ($200/lot) -> 0.005 lots < min_lot (0.01) -> SKIP!
    cfg_small = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("100.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="risk_pct_equity",
            risk_pct=Decimal("1.0"),
        ),
    )
    res_small = run_causal_simulation(bars, signals, cfg_small)
    assert len(res_small.trades) == 0
    assert res_small.skipped_risk_too_small_count == 2

    # Balance=5000, risk_pct=1% -> $50 risk. SL=15 pips ($150/lot) -> 50/150 = 0.3333 -> floored to 0.33 lots
    cfg_ok = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("7.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("15"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="risk_pct_equity",
            risk_pct=Decimal("1.0"),
        ),
    )
    res_ok = run_causal_simulation(bars, signals, cfg_ok)
    assert len(res_ok.trades) == 1
    assert res_ok.trades[0].volume_lots == Decimal("0.33")


def test_session_wrap_around_and_spread_guards():
    # Session 22..06 UTC: 23:00 allowed, 12:00 blocked by session; high spread blocked by spread guard
    t_noon = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    t_night = datetime(2026, 3, 2, 23, 0, tzinfo=UTC)
    bars = [
        _bar(t_noon - timedelta(hours=1), "1.1000", "1.1010", "1.0990", "1.1000"),
        _bar(
            t_noon, "1.1000", "1.1010", "1.0990", "1.1005", spread_points=10
        ),  # outside session 22..06
        _bar(
            t_night - timedelta(hours=2), "1.1005", "1.1015", "1.0995", "1.1010"
        ),  # 21:00 outside session 22..06
        _bar(
            t_night, "1.1010", "1.1020", "1.1000", "1.1015", spread_points=50
        ),  # 23:00 in session, 5.0 pips > max_spread_pips=2.0
        _bar(
            t_night + timedelta(hours=1), "1.1015", "1.1060", "1.1010", "1.1055", spread_points=10
        ),  # 00:00 in session, 1.0 pip -> allowed!
    ]
    signals = [
        CausalSignal(bar_index=i, time=b.time, desired_side="BUY", volume_lots=Decimal("0.10"))
        for i, b in enumerate(bars)
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=10,
        slippage_points=0,
        commission_per_lot=Decimal("7.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.10"),
        ),
        execution_guards=ExecutionGuards(
            session_start_utc=22,
            session_end_utc=6,
            max_spread_pips=Decimal("2.0"),
            max_spread_to_sl_ratio=Decimal("0.15"),
        ),
    )
    res = run_causal_simulation(bars, signals, cfg)
    assert res.spread_blocked_count == 1
    assert len(res.trades) == 1
    assert res.trades[0].entry_time == bars[4].time


def test_overnight_swap_and_wednesday_triple_swap_reconcile_to_cent():
    # Wednesday 2026-03-04 20:00 -> 21:00 -> 22:00 UTC crosses 21:00 UTC rollover (weekday == 2 -> 3x swap!)
    # Thursday 2026-03-05 21:00 UTC -> 1x swap! Total = 4x swap nights.
    t_start = datetime(2026, 3, 4, 19, 0, tzinfo=UTC)
    bars = [
        _bar(t_start + timedelta(hours=i), "1.1000", "1.1010", "1.0990", "1.1000")
        for i in range(30)
    ]
    signals = [
        CausalSignal(
            bar_index=0, time=bars[0].time, desired_side="BUY", volume_lots=Decimal("0.20")
        ),
    ] + [
        CausalSignal(bar_index=i, time=b.time, desired_side=None, volume_lots=Decimal("0.20"))
        for i, b in enumerate(bars[1:], start=1)
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("7.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("100"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.20"),
        ),
        symbol_spec=SymbolSpecOverride(
            swap_long_per_lot_night=Decimal("-5.00"),
            swap_short_per_lot_night=Decimal("2.00"),
            triple_swap_weekday=2,
            rollover_hour_utc=21,
        ),
    )
    res = run_causal_simulation(bars, signals, cfg)
    assert len(res.trades) == 1
    t = res.trades[0]
    # 0.20 lots * -5.00 * (3 on Wed + 1 on Thu) = -4.00 USD
    assert t.swap_usd == Decimal("-4.00")
    assert res.total_swap_usd == Decimal("-4.00")
    report = reconcile_backtest_accounting(
        initial_balance=cfg.initial_balance,
        trades=res.trades,
        equity_curve=res.equity_curve,
        actual_final_balance=res.final_balance,
    )
    assert report.ok is True
    assert report.delta == Decimal("0.00")


def test_monotonic_r_multiple_trailing_stop_never_widens():
    t0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    bars = [
        _bar(t0, "1.1000", "1.1010", "1.0990", "1.1005"),
        # Entry at 1.1005, SL=1.0985 (20 pips), close=1.1045 -> trail SL = 1.1045 - 0.0020 = 1.1025
        _bar(t0 + timedelta(hours=1), "1.1005", "1.1050", "1.1000", "1.1045"),
        # Pullback close=1.1030 (still above 1.1025): 1.1030 - 0.0020 = 1.1010 < 1.1025, MUST NOT widen below 1.1025
        _bar(t0 + timedelta(hours=2), "1.1045", "1.1048", "1.1026", "1.1030"),
        # Next bar drops to 1.1020 -> exits at trailed SL 1.10250!
        _bar(t0 + timedelta(hours=3), "1.1030", "1.1032", "1.1015", "1.1020"),
    ]
    signals = [
        CausalSignal(
            bar_index=i,
            time=b.time,
            desired_side="BUY" if i == 0 else None,
            volume_lots=Decimal("0.10"),
        )
        for i, b in enumerate(bars)
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("5.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.10"),
            trail_mode="r_multiple",
            trail_r_mult=Decimal("1.0"),
        ),
    )
    res = run_causal_simulation(bars, signals, cfg)
    assert len(res.trades) == 1
    assert res.trades[0].exit_reason == "SL"
    assert res.trades[0].initial_sl == Decimal("1.09850")
    assert res.trades[0].final_sl == Decimal("1.10250")
    assert res.trades[0].exit_price == Decimal("1.10250")
    assert res.trades[0].net_pnl == Decimal("20.00")
