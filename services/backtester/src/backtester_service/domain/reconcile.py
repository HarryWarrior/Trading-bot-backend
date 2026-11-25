"""Decimal accounting reconciliation guard for simulated backtests."""

from __future__ import annotations

from decimal import Decimal

from backtester_service.domain.models import EquityPoint, ReconciliationReport, SimulatedTrade

_TOLERANCE = Decimal("0.01")


def reconcile_backtest_accounting(
    *,
    initial_balance: Decimal,
    trades: list[SimulatedTrade],
    equity_curve: list[EquityPoint],
    actual_final_balance: Decimal,
) -> ReconciliationReport:
    """Verify ``initial_balance + sum(net_pnl) == final_balance`` with Decimal precision."""
    expected_final = (initial_balance + sum((t.net_pnl for t in trades), Decimal("0.00"))).quantize(
        Decimal("0.01")
    )
    delta = abs(expected_final - actual_final_balance.quantize(Decimal("0.01")))
    issues: list[str] = []
    if delta > _TOLERANCE:
        issues.append(
            f"Final balance mismatch: expected {expected_final}, got {actual_final_balance} (delta={delta})"
        )
    if equity_curve:
        last_curve_bal = equity_curve[-1].balance.quantize(Decimal("0.01"))
        if abs(last_curve_bal - actual_final_balance.quantize(Decimal("0.01"))) > _TOLERANCE:
            issues.append(
                f"Equity curve end balance {last_curve_bal} != final balance {actual_final_balance}"
            )
    return ReconciliationReport(
        ok=len(issues) == 0,
        initial_balance=initial_balance,
        expected_final_balance=expected_final,
        actual_final_balance=actual_final_balance,
        delta=delta,
        issues=tuple(issues),
    )
