"""Unit tests for pure Python/NumPy risk metrics (no quantstats bloat)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backtester_service.domain.metrics import compute_risk_metrics, select_representative_picks
from backtester_service.domain.models import EquityPoint, SimulatedTrade

T0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)


def _trade(idx: int, pnl: str) -> SimulatedTrade:
    val = Decimal(pnl)
    return SimulatedTrade(
        trade_number=idx,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        entry_time=T0 + timedelta(days=idx),
        entry_price=Decimal("1.1000"),
        exit_time=T0 + timedelta(days=idx, hours=4),
        exit_price=Decimal("1.1010"),
        sl=Decimal("1.0950"),
        tp=Decimal("1.1050"),
        exit_reason="TP" if val > 0 else "SL",
        gross_pnl=val + Decimal("0.70"),
        commission=Decimal("0.70"),
        net_pnl=val,
        intra_bar_ambiguous=False,
    )


def test_compute_risk_metrics_handles_mixed_equity_and_drawdown():
    initial = Decimal("5000.00")
    curve = [
        EquityPoint(
            time=T0 + timedelta(days=0),
            balance=Decimal("5000"),
            equity=Decimal("5000"),
            drawdown_pct=Decimal("0"),
        ),
        EquityPoint(
            time=T0 + timedelta(days=1),
            balance=Decimal("5100"),
            equity=Decimal("5100"),
            drawdown_pct=Decimal("0"),
        ),
        EquityPoint(
            time=T0 + timedelta(days=2),
            balance=Decimal("4998"),
            equity=Decimal("4998"),
            drawdown_pct=Decimal("2.00"),
        ),
        EquityPoint(
            time=T0 + timedelta(days=3),
            balance=Decimal("5250"),
            equity=Decimal("5250"),
            drawdown_pct=Decimal("0"),
        ),
    ]
    trades = [_trade(1, "100.00"), _trade(2, "-102.00"), _trade(3, "252.00")]

    metrics = compute_risk_metrics(initial, curve, trades, bars_per_year=252)

    assert metrics.total_trades == 3
    assert metrics.winning_trades == 2
    assert metrics.losing_trades == 1
    assert metrics.net_profit == Decimal("250.00")
    assert metrics.max_drawdown_usd == Decimal("102.00")
    assert metrics.max_drawdown_pct == Decimal("2.00")
    assert metrics.profit_factor > Decimal("3.0")
    assert metrics.sharpe_ratio > Decimal("0")
    assert metrics.ulcer_index > Decimal("0")
    assert metrics.var_95_pct >= Decimal("0")
    assert metrics.cvar_95_pct >= metrics.var_95_pct


def test_compute_risk_metrics_handles_zero_trades_safely():
    initial = Decimal("5000.00")
    curve = [
        EquityPoint(time=T0, balance=initial, equity=initial, drawdown_pct=Decimal("0")),
    ]
    metrics = compute_risk_metrics(initial, curve, [])
    assert metrics.total_trades == 0
    assert metrics.profit_factor is None
    assert metrics.sharpe_ratio == Decimal("0.00")
    assert metrics.max_drawdown_usd == Decimal("0.00")
    assert metrics.avg_r is None
    assert metrics.expectancy_r is None
    assert metrics.sqn is None


def test_r_multiple_metrics_sqn_and_representative_picks():
    initial = Decimal("5000.00")
    curve = [
        EquityPoint(time=T0, balance=initial, equity=initial, drawdown_pct=Decimal("0")),
        EquityPoint(
            time=T0 + timedelta(days=10),
            balance=Decimal("5150.00"),
            equity=Decimal("5150.00"),
            drawdown_pct=Decimal("0"),
        ),
    ]
    trades = [
        SimulatedTrade(
            trade_number=1,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.10"),
            entry_time=T0,
            entry_price=Decimal("1.1000"),
            exit_time=T0 + timedelta(hours=4),
            exit_price=Decimal("1.1040"),
            sl=Decimal("1.0980"),
            tp=Decimal("1.1040"),
            exit_reason="TP",
            gross_pnl=Decimal("40.00"),
            commission=Decimal("0.70"),
            net_pnl=Decimal("39.30"),
            r_multiple=Decimal("1.9650"),
            swap_usd=Decimal("0.00"),
        ),
        SimulatedTrade(
            trade_number=2,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.10"),
            entry_time=T0 + timedelta(days=1),
            entry_price=Decimal("1.1000"),
            exit_time=T0 + timedelta(days=1, hours=4),
            exit_price=Decimal("1.1050"),
            sl=Decimal("1.0980"),
            tp=Decimal("1.1050"),
            exit_reason="TP",
            gross_pnl=Decimal("50.00"),
            commission=Decimal("0.70"),
            net_pnl=Decimal("49.30"),
            r_multiple=Decimal("2.4650"),
            swap_usd=Decimal("0.00"),
        ),
        SimulatedTrade(
            trade_number=3,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.10"),
            entry_time=T0 + timedelta(days=2),
            entry_price=Decimal("1.1000"),
            exit_time=T0 + timedelta(days=2, hours=4),
            exit_price=Decimal("1.0980"),
            sl=Decimal("1.0980"),
            tp=Decimal("1.1040"),
            exit_reason="SL",
            gross_pnl=Decimal("-20.00"),
            commission=Decimal("0.70"),
            net_pnl=Decimal("-20.70"),
            r_multiple=Decimal("-1.0350"),
            swap_usd=Decimal("0.00"),
        ),
        SimulatedTrade(
            trade_number=4,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.10"),
            entry_time=T0 + timedelta(days=3),
            entry_price=Decimal("1.1000"),
            exit_time=T0 + timedelta(days=3, hours=4),
            exit_price=Decimal("1.1010"),
            sl=Decimal("1.0980"),
            tp=Decimal("1.1040"),
            exit_reason="SIGNAL",
            gross_pnl=Decimal("10.00"),
            commission=Decimal("0.70"),
            net_pnl=Decimal("9.30"),
            r_multiple=Decimal("0.4650"),
            swap_usd=Decimal("-1.00"),
        ),
    ]

    metrics = compute_risk_metrics(
        initial,
        curve,
        trades,
        bars_per_year=252,
        total_swap_usd=Decimal("-1.00"),
        skipped_risk_too_small_count=2,
        spread_blocked_count=3,
        exposure_pct=Decimal("40.00"),
        turnover_per_30d=Decimal("1.20"),
    )
    assert metrics.avg_r == Decimal("0.9650")
    assert metrics.expectancy_r == Decimal("0.9650")
    assert metrics.sqn is not None and metrics.sqn > Decimal("0")
    assert metrics.total_swap_usd == Decimal("-1.00")
    assert metrics.skipped_risk_too_small_count == 2
    assert metrics.spread_blocked_count == 3
    assert metrics.exposure_pct == Decimal("40.00")
    assert metrics.turnover_per_30d == Decimal("1.20")

    picks = select_representative_picks(trades)
    # Two TP trades (#1 net 39.30, #2 net 49.30) -> lower index (0) -> trade_number 1
    assert picks.winning_tp == 1
    assert picks.losing_sl == 3
    assert picks.signal_close == 4


def test_payoff_ratio_computation_and_edge_cases():
    initial = Decimal("5000.00")
    curve = [
        EquityPoint(time=T0, balance=initial, equity=initial, drawdown_pct=Decimal("0")),
        EquityPoint(
            time=T0 + timedelta(days=2),
            balance=Decimal("5100.00"),
            equity=Decimal("5100.00"),
            drawdown_pct=Decimal("0"),
        ),
    ]
    # Wins: 100.00, 50.00 -> avg_win = 75.00
    # Losses: -30.00, -20.00 -> avg_loss = 25.00 -> payoff_ratio = 3.00
    mixed = [_trade(1, "100.00"), _trade(2, "50.00"), _trade(3, "-30.00"), _trade(4, "-20.00")]
    m_mixed = compute_risk_metrics(initial, curve, mixed)
    assert m_mixed.payoff_ratio == Decimal("3.00")

    # Rounding ROUND_HALF_UP check: avg_win = 10.05, avg_loss = 4.00 -> 2.5125 -> 2.51;
    # avg_win = 1.00, avg_loss = 0.08 -> 12.50; avg_win = 1.015? Use 10.00 / 8.00 = 1.25;
    # Use 5.00 / 4.00 = 1.25; 1.005: 201 / 200 -> 1.005 -> 1.01
    half_up = [_trade(1, "201.00"), _trade(2, "-200.00")]
    assert compute_risk_metrics(initial, curve, half_up).payoff_ratio == Decimal("1.01")

    # All wins -> None
    all_wins = [_trade(1, "50.00"), _trade(2, "25.00")]
    assert compute_risk_metrics(initial, curve, all_wins).payoff_ratio is None

    # All losses -> None
    all_losses = [_trade(1, "-50.00"), _trade(2, "-25.00")]
    assert compute_risk_metrics(initial, curve, all_losses).payoff_ratio is None

    # Break-even trade only (gross_loss == 0) -> None
    breakeven_only = [_trade(1, "50.00"), _trade(2, "0.00")]
    assert compute_risk_metrics(initial, curve, breakeven_only).payoff_ratio is None

    # Zero trades -> None
    assert compute_risk_metrics(initial, curve, []).payoff_ratio is None
