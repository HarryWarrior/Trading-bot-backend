"""Pure domain cross-market aggregation for Spec 020 multi-market backtesting."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from backtester_service.domain.models import (
    BacktestBatchAggregate,
    BatchSymbolItem,
    EquityPoint,
    NormalizedEquitySeries,
    RiskMetrics,
    RunStatus,
)

_QUANT_2 = Decimal("0.01")
_HUNDRED = Decimal("100")
_MIN_TRADES_TO_PASS = 10
_MIN_PF_TO_PASS = Decimal("1.15")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_QUANT_2, rounding=ROUND_HALF_UP)


def evaluate_symbol_pass(metrics: RiskMetrics | None) -> bool:
    """Deterministic v1 pass gate: trades >= 10, net_profit > 0, profit_factor >= 1.15."""
    if metrics is None:
        return False
    if metrics.total_trades < _MIN_TRADES_TO_PASS:
        return False
    if metrics.net_profit <= Decimal("0"):
        return False
    if metrics.profit_factor is None or metrics.profit_factor < _MIN_PF_TO_PASS:
        return False
    return True


def _downsample(
    points: list[tuple[datetime, Decimal]], max_points: int
) -> list[tuple[datetime, Decimal]]:
    if max_points < 2 or len(points) <= max_points:
        return points
    last_idx = len(points) - 1
    step = last_idx / (max_points - 1)
    indices = sorted({0, last_idx, *(round(i * step) for i in range(max_points))})
    return [points[i] for i in indices]


def normalize_equity_curve(
    curve: list[EquityPoint],
    initial_balance: Decimal,
    *,
    max_points: int = 200,
) -> list[tuple[datetime, Decimal]]:
    """Convert absolute equity curve to percentage return relative to initial_balance."""
    if not curve or initial_balance <= Decimal("0"):
        return []
    raw = [
        (pt.time, _q2(((pt.equity - initial_balance) / initial_balance) * _HUNDRED)) for pt in curve
    ]
    return _downsample(raw, max_points)


def compute_composite_curve(
    normalized_by_symbol: dict[str, list[tuple[datetime, Decimal]]],
    *,
    max_points: int = 200,
) -> list[tuple[datetime, Decimal]]:
    """Equal-weight composite % return across completed symbols using step-held forward fill."""
    non_empty = {sym: pts for sym, pts in normalized_by_symbol.items() if pts}
    if not non_empty:
        return []
    all_times = sorted({ts for pts in non_empty.values() for ts, _ in pts})
    cursors = {sym: 0 for sym in non_empty}
    latest = {sym: Decimal("0") for sym in non_empty}
    n_syms = Decimal(len(non_empty))

    composite: list[tuple[datetime, Decimal]] = []
    for ts in all_times:
        total = Decimal("0")
        for sym, pts in non_empty.items():
            idx = cursors[sym]
            while idx < len(pts) and pts[idx][0] <= ts:
                latest[sym] = pts[idx][1]
                idx += 1
            cursors[sym] = idx
            total += latest[sym]
        composite.append((ts, _q2(total / n_syms)))

    return _downsample(composite, max_points)


def _median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return _q2(ordered[mid])
    return _q2((ordered[mid - 1] + ordered[mid]) / Decimal("2"))


def _mean(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return _q2(sum(values, Decimal("0")) / Decimal(len(values)))


def compute_batch_aggregate(
    items: list[BatchSymbolItem],
    curves_by_symbol: dict[str, list[EquityPoint]],
    initial_balance: Decimal,
    *,
    max_points: int = 200,
) -> BacktestBatchAggregate:
    total = len(items)
    completed = [it for it in items if it.status == RunStatus.COMPLETED]
    failed = [it for it in items if it.status == RunStatus.FAILED]
    passed = [it for it in completed if it.passed]

    pass_rate = (
        _q2((Decimal(len(passed)) / Decimal(len(completed))) * _HUNDRED)
        if completed
        else Decimal("0.00")
    )

    pfs = [it.profit_factor for it in completed if it.profit_factor is not None]
    exp_rs = [it.expectancy_r for it in completed if it.expectancy_r is not None]
    returns = [it.return_pct for it in completed if it.return_pct is not None]
    dds = [it.max_drawdown_pct for it in completed if it.max_drawdown_pct is not None]

    ranked = [it for it in completed if it.return_pct is not None]
    ranked.sort(key=lambda it: (it.return_pct or Decimal("0"), it.symbol))
    worst_symbol = ranked[0].symbol if ranked else None
    best_symbol = ranked[-1].symbol if ranked else None

    normalized_map: dict[str, list[tuple[datetime, Decimal]]] = {}
    symbol_curves: list[NormalizedEquitySeries] = []
    for it in completed:
        pts = normalize_equity_curve(
            curves_by_symbol.get(it.symbol, []),
            initial_balance,
            max_points=max_points,
        )
        if pts:
            normalized_map[it.symbol] = pts
            symbol_curves.append(NormalizedEquitySeries(symbol=it.symbol, points=pts))

    composite_curve = compute_composite_curve(normalized_map, max_points=max_points)

    return BacktestBatchAggregate(
        total_symbols=total,
        completed_symbols=len(completed),
        failed_symbols=len(failed),
        passed_symbols=len(passed),
        pass_rate_pct=pass_rate,
        median_profit_factor=_median(pfs),
        mean_expectancy_r=_mean(exp_rs),
        mean_return_pct=_mean(returns),
        worst_max_drawdown_pct=_q2(max(dds)) if dds else None,
        best_symbol=best_symbol,
        worst_symbol=worst_symbol,
        symbol_curves=symbol_curves,
        composite_curve=composite_curve,
    )
