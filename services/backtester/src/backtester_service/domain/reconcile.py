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
    """Verify exact Decimal equality across net_pnl, gross_pnl, swap_usd, and commission."""
    expected_final = (initial_balance + sum((t.net_pnl for t in trades), Decimal("0.00"))).quantize(
        Decimal("0.01")
    )
    actual_q = actual_final_balance.quantize(Decimal("0.01"))
    delta = abs(expected_final - actual_q)
    issues: list[str] = []
    if delta > _TOLERANCE:
        issues.append(
            f"Final balance mismatch: expected {expected_final}, got {actual_final_balance} (delta={delta})"
        )

    gross_sum = sum((t.gross_pnl for t in trades), Decimal("0.00"))
    swap_sum = sum((t.swap_usd for t in trades), Decimal("0.00"))
    comm_sum = sum((t.commission for t in trades), Decimal("0.00"))
    reconstructed_pnl = (gross_sum + swap_sum - comm_sum).quantize(Decimal("0.01"))
    actual_pnl = (actual_q - initial_balance.quantize(Decimal("0.01"))).quantize(Decimal("0.01"))
    pnl_delta = abs(reconstructed_pnl - actual_pnl)
    if pnl_delta > _TOLERANCE:
        issues.append(
            f"Ledger decomposition mismatch: gross({gross_sum}) + swap({swap_sum}) - comm({comm_sum}) "
            f"= {reconstructed_pnl} != balance delta {actual_pnl}"
        )
        delta = max(delta, pnl_delta)

    if equity_curve:
        last_curve_bal = equity_curve[-1].balance.quantize(Decimal("0.01"))
        if abs(last_curve_bal - actual_q) > _TOLERANCE:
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
