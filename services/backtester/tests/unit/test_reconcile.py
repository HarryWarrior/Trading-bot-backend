"""Unit tests for Decimal backtest ledger accounting reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backtester_service.domain.models import EquityPoint, SimulatedTrade
from backtester_service.domain.reconcile import reconcile_backtest_accounting

T0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


def _trade(pnl: str) -> SimulatedTrade:
    val = Decimal(pnl)
    return SimulatedTrade(
        trade_number=1,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        entry_time=T0,
        entry_price=Decimal("1.1000"),
        exit_time=T0 + timedelta(minutes=15),
        exit_price=Decimal("1.1020"),
        sl=None,
        tp=None,
        exit_reason="SIGNAL",
        gross_pnl=val + Decimal("0.70"),
        commission=Decimal("0.70"),
        net_pnl=val,
    )


def test_reconcile_passes_when_balance_equals_initial_plus_net_pnls():
    report = reconcile_backtest_accounting(
        initial_balance=Decimal("5000.00"),
        trades=[_trade("49.30"), _trade("-10.00")],
        equity_curve=[
            EquityPoint(
                time=T0,
                balance=Decimal("5039.30"),
                equity=Decimal("5039.30"),
                drawdown_pct=Decimal("0"),
            )
        ],
        actual_final_balance=Decimal("5039.30"),
    )
    assert report.ok is True
    assert report.delta == Decimal("0.00")


def test_reconcile_flags_tampered_balance():
    report = reconcile_backtest_accounting(
        initial_balance=Decimal("5000.00"),
        trades=[_trade("49.30")],
        equity_curve=[
            EquityPoint(
                time=T0,
                balance=Decimal("5100.00"),
                equity=Decimal("5100.00"),
                drawdown_pct=Decimal("0"),
            )
        ],
        actual_final_balance=Decimal("5100.00"),
    )
    assert report.ok is False
    assert report.delta == Decimal("50.70")
    assert len(report.issues) >= 1
