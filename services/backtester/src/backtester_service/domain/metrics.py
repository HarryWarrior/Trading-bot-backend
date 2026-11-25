"""Pure Python + NumPy institutional risk and performance metrics (ADR 0005)."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal

import numpy as np

from backtester_service.domain.models import EquityPoint, RiskMetrics, SimulatedTrade

_CENT = Decimal("0.01")


def _d(val: float, quant: str = "0.01") -> Decimal:
    if math.isnan(val) or math.isinf(val):
        return Decimal("0.00")
    return Decimal(str(round(val, 6))).quantize(Decimal(quant), rounding=ROUND_HALF_UP)


def compute_risk_metrics(
    initial_balance: Decimal,
    equity_curve: list[EquityPoint],
    trades: list[SimulatedTrade],
    *,
    bars_per_year: int = 252 * 96,
) -> RiskMetrics:
    total = len(trades)
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gross_profit = sum((t.net_pnl for t in wins), Decimal("0.00")).quantize(_CENT)
    gross_loss = sum((abs(t.net_pnl) for t in losses), Decimal("0.00")).quantize(_CENT)
    net_profit = sum((t.net_pnl for t in trades), Decimal("0.00")).quantize(_CENT)
    win_rate = (
        (Decimal(len(wins)) / Decimal(total) * Decimal("100")).quantize(_CENT)
        if total > 0
        else Decimal("0.00")
    )
    profit_factor = (gross_profit / gross_loss).quantize(_CENT) if gross_loss > 0 else None
    expectancy = (net_profit / Decimal(total)).quantize(_CENT) if total > 0 else Decimal("0.00")

    max_dd_usd = Decimal("0.00")
    max_dd_pct = Decimal("0.00")
    peak = initial_balance
    dd_pct_series: list[float] = []
    for pt in equity_curve:
        if pt.equity > peak:
            peak = pt.equity
        dd = peak - pt.equity
        if dd > max_dd_usd:
            max_dd_usd = dd
        pct = float((dd / peak) * Decimal("100")) if peak > 0 else 0.0
        dd_pct_series.append(pct)
        if Decimal(str(round(pct, 2))) > max_dd_pct:
            max_dd_pct = Decimal(str(round(pct, 2))).quantize(_CENT)

    ulcer = (
        _d(float(np.sqrt(np.mean(np.square(np.array(dd_pct_series, dtype=float))))))
        if dd_pct_series
        else Decimal("0.00")
    )

    sharpe = Decimal("0.00")
    sortino = Decimal("0.00")
    cagr = Decimal("0.00")
    var_95 = Decimal("0.00")
    cvar_95 = Decimal("0.00")

    if len(equity_curve) >= 2:
        arr = np.array([float(pt.equity) for pt in equity_curve], dtype=float)
        prev = arr[:-1]
        safe_prev = np.where(prev > 0, prev, 1.0)
        returns = (arr[1:] - prev) / safe_prev
        if returns.size >= 1:
            std = float(np.std(returns, ddof=1)) if returns.size > 1 else 0.0
            mean_r = float(np.mean(returns))
            ann_factor = math.sqrt(max(bars_per_year, 1))
            if std > 0:
                sharpe = _d((mean_r / std) * ann_factor)
            downside = returns[returns < 0]
            if downside.size > 0:
                down_dev = float(np.sqrt(np.mean(np.square(downside))))
                if down_dev > 0:
                    sortino = _d((mean_r / down_dev) * ann_factor)
            # Historical VaR / CVaR expressed as positive % loss magnitude
            q05 = float(np.percentile(returns, 5))
            tail = returns[returns <= q05]
            var_95 = _d(max(0.0, -q05 * 100.0))
            if tail.size > 0:
                cvar_95 = _d(max(0.0, -float(np.mean(tail)) * 100.0))

        # CAGR using elapsed wall time when >= 1 day else bar-count fallback
        days = max(
            (equity_curve[-1].time - equity_curve[0].time).total_seconds() / 86400.0,
            len(equity_curve) / max(bars_per_year / 365.0, 1.0),
        )
        years = max(days / 365.0, 1.0 / 365.0)
        end_eq = float(equity_curve[-1].equity)
        start_eq = float(initial_balance)
        if start_eq > 0 and end_eq > 0:
            cagr = _d(((end_eq / start_eq) ** (1.0 / years) - 1.0) * 100.0)

    calmar = (cagr / max_dd_pct).quantize(_CENT) if max_dd_pct > 0 else Decimal("0.00")

    return RiskMetrics(
        total_trades=total,
        winning_trades=len(wins),
        losing_trades=len(losses),
        win_rate_pct=win_rate,
        net_profit=net_profit,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        profit_factor=profit_factor,
        expectancy=expectancy,
        max_drawdown_usd=max_dd_usd.quantize(_CENT),
        max_drawdown_pct=max_dd_pct.quantize(_CENT),
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        cagr_pct=cagr,
        ulcer_index=ulcer,
        var_95_pct=var_95,
        cvar_95_pct=cvar_95,
    )
