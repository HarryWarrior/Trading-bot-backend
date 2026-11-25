"""Unit tests for pure Python/NumPy risk metrics (no quantstats bloat)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backtester_service.domain.metrics import compute_risk_metrics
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
