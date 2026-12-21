"""Pure Decimal Backtest-vs-Broker-Demo Parity Drift Monitor."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal


@dataclass(frozen=True)
class BaselineMetrics:
    trades: int
    win_rate_pct: Decimal
    avg_r: Decimal
    expectancy_r: Decimal
    profit_factor: Decimal
    assumed_spread_points: Decimal
    assumed_slippage_points: Decimal
    return_pct: Decimal
    max_drawdown_pct: Decimal


@dataclass(frozen=True)
class ActualDemoMetrics:
    trades: int
    win_rate_pct: Decimal
    avg_r: Decimal
    expectancy_r: Decimal
    profit_factor: Decimal
    actual_avg_spread_points: Decimal
    actual_avg_slippage_points: Decimal
    fill_rate_pct: Decimal
    net_pnl_usd: Decimal


@dataclass(frozen=True)
class DemoTradeSample:
    net_pnl_usd: Decimal
    r_multiple: Decimal | None = None
    spread_points: Decimal | None = None
    slippage_points: Decimal | None = None


@dataclass(frozen=True)
class ParityDriftReport:
    deployment_id: str
    baseline_backtest_run_id: str | None
    status: Literal["in_sync", "mild_drift", "high_drift"]
    sufficient_sample: bool
    baseline: BaselineMetrics | None
    actual: ActualDemoMetrics
    reasons: tuple[str, ...] = ()
    unpriced_closures_count: int = 0


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def compute_parity_drift(
    *,
    deployment_id: str,
    baseline_backtest_run_id: str | None,
    baseline: BaselineMetrics | None,
    trades: Sequence[DemoTradeSample],
    orders_queued: int,
    orders_filled: int,
    min_sample_trades: int = 5,
    unpriced_closures_count: int = 0,
) -> ParityDriftReport:
    """Compare realized broker-demo metrics against baseline backtest metrics."""
    count = len(trades)
    wins = sum(1 for t in trades if t.net_pnl_usd > 0)
    win_rate = (
        _q2(Decimal(wins) / Decimal(count) * Decimal("100")) if count > 0 else Decimal("0.00")
    )

    r_vals = [t.r_multiple for t in trades if t.r_multiple is not None]
    avg_r = _q4(sum(r_vals, Decimal("0")) / Decimal(len(r_vals))) if r_vals else Decimal("0.0000")

    gross_profit = sum((t.net_pnl_usd for t in trades if t.net_pnl_usd > 0), Decimal("0.00"))
    gross_loss = abs(sum((t.net_pnl_usd for t in trades if t.net_pnl_usd < 0), Decimal("0.00")))
    if gross_loss > 0:
        pf = _q2(gross_profit / gross_loss)
    elif gross_profit > 0:
        pf = Decimal("99.99")
    else:
        pf = Decimal("0.00")

    spread_vals = [t.spread_points for t in trades if t.spread_points is not None]
    avg_spread = (
        _q2(sum(spread_vals, Decimal("0")) / Decimal(len(spread_vals)))
        if spread_vals
        else Decimal("0.00")
    )
    slip_vals = [t.slippage_points for t in trades if t.slippage_points is not None]
    avg_slip = (
        _q2(sum(slip_vals, Decimal("0")) / Decimal(len(slip_vals)))
        if slip_vals
        else Decimal("0.00")
    )
    fill_rate = (
        _q2(Decimal(orders_filled) / Decimal(orders_queued) * Decimal("100"))
        if orders_queued > 0
        else Decimal("100.00")
    )
    net_pnl = _q2(sum((t.net_pnl_usd for t in trades), Decimal("0.00")))

    actual = ActualDemoMetrics(
        trades=count,
        win_rate_pct=win_rate,
        avg_r=avg_r,
        expectancy_r=avg_r,
        profit_factor=pf,
        actual_avg_spread_points=avg_spread,
        actual_avg_slippage_points=avg_slip,
        fill_rate_pct=fill_rate,
        net_pnl_usd=net_pnl,
    )

    sufficient = count >= min_sample_trades
    if baseline is None:
        return ParityDriftReport(
            deployment_id=deployment_id,
            baseline_backtest_run_id=baseline_backtest_run_id,
            status="in_sync",
            sufficient_sample=sufficient,
            baseline=None,
            actual=actual,
            reasons=("No baseline backtest linked",),
            unpriced_closures_count=unpriced_closures_count,
        )

    if not sufficient:
        return ParityDriftReport(
            deployment_id=deployment_id,
            baseline_backtest_run_id=baseline_backtest_run_id,
            status="in_sync",
            sufficient_sample=False,
            baseline=baseline,
            actual=actual,
            reasons=(
                f"Need at least {min_sample_trades} closed trades for parity drift evaluation",
            ),
            unpriced_closures_count=unpriced_closures_count,
        )

    reasons: list[str] = []
    win_diff = abs(actual.win_rate_pct - baseline.win_rate_pct)
    exp_diff = abs(actual.expectancy_r - baseline.expectancy_r)
    spread_excess = actual.actual_avg_spread_points - baseline.assumed_spread_points
    slip_excess = actual.actual_avg_slippage_points - baseline.assumed_slippage_points

    high = False
    mild = False

    if win_diff >= Decimal("20.0"):
        high = True
        reasons.append(f"Win rate diverged by {win_diff} pp")
    elif win_diff >= Decimal("10.0"):
        mild = True
        reasons.append(f"Win rate diverged by {win_diff} pp")

    if exp_diff >= Decimal("0.50"):
        high = True
        reasons.append(f"Expectancy diverged by {exp_diff} R")
    elif exp_diff >= Decimal("0.25"):
        mild = True
        reasons.append(f"Expectancy diverged by {exp_diff} R")

    if spread_excess >= Decimal("15.0"):
        high = True
        reasons.append(f"Spread exceeded baseline by {spread_excess} pts")
    elif spread_excess >= Decimal("5.0"):
        mild = True
        reasons.append(f"Spread exceeded baseline by {spread_excess} pts")

    if slip_excess >= Decimal("10.0"):
        high = True
        reasons.append(f"Slippage exceeded baseline by {slip_excess} pts")
    elif slip_excess >= Decimal("3.0"):
        mild = True
        reasons.append(f"Slippage exceeded baseline by {slip_excess} pts")

    if fill_rate < Decimal("80.0"):
        high = True
        reasons.append(f"Order fill rate dropped to {fill_rate}%")
    elif fill_rate < Decimal("95.0"):
        mild = True
        reasons.append(f"Order fill rate at {fill_rate}%")

    status: Literal["in_sync", "mild_drift", "high_drift"] = (
        "high_drift" if high else ("mild_drift" if mild else "in_sync")
    )
    return ParityDriftReport(
        deployment_id=deployment_id,
        baseline_backtest_run_id=baseline_backtest_run_id,
        status=status,
        sufficient_sample=True,
        baseline=baseline,
        actual=actual,
        reasons=tuple(reasons),
        unpriced_closures_count=unpriced_closures_count,
    )
