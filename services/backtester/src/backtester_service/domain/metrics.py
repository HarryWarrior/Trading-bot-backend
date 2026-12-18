"""Pure Python + NumPy institutional risk, R-multiple, and pick metrics (ADR 0005)."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal

import numpy as np

from backtester_service.domain.models import (
    EquityPoint,
    RepresentativePicks,
    RiskMetrics,
    SimulatedTrade,
)

_CENT = Decimal("0.01")
_R_DP = Decimal("0.0001")


def _d(val: float, quant: str = "0.01") -> Decimal:
    if math.isnan(val) or math.isinf(val):
        return Decimal("0.00")
    return Decimal(str(round(val, 6))).quantize(Decimal(quant), rounding=ROUND_HALF_UP)


def compute_turnover_per_30d(
    trades: list[SimulatedTrade],
    equity_curve: list[EquityPoint],
    *,
    bars_per_year: int = 252 * 96,
) -> Decimal:
    if not trades or len(equity_curve) < 2:
        return Decimal("0.00")
    elapsed_days = max(
        (equity_curve[-1].time - equity_curve[0].time).total_seconds() / 86400.0,
        len(equity_curve) / max(bars_per_year / 365.0, 1.0),
        1.0 / 24.0,
    )
    total_lots = sum(float(t.volume_lots) for t in trades)
    return _d((total_lots / elapsed_days) * 30.0)


def select_representative_picks(trades: list[SimulatedTrade]) -> RepresentativePicks:
    """Select median net_pnl trade_number for TP, SL, and SIGNAL/END_OF_BACKTEST categories."""

    def _median_trade_number(group: list[SimulatedTrade]) -> int | None:
        if not group:
            return None
        ordered = sorted(group, key=lambda t: (t.net_pnl, t.trade_number))
        return ordered[(len(ordered) - 1) // 2].trade_number

    tp_group = [t for t in trades if t.exit_reason == "TP"]
    sl_group = [t for t in trades if t.exit_reason == "SL"]
    sig_group = [t for t in trades if t.exit_reason in ("SIGNAL", "END_OF_BACKTEST")]
    return RepresentativePicks(
        winning_tp=_median_trade_number(tp_group),
        losing_sl=_median_trade_number(sl_group),
        signal_close=_median_trade_number(sig_group),
    )


def compute_risk_metrics(
    initial_balance: Decimal,
    equity_curve: list[EquityPoint],
    trades: list[SimulatedTrade],
    *,
    bars_per_year: int = 252 * 96,
    total_swap_usd: Decimal | None = None,
    skipped_risk_too_small_count: int = 0,
    spread_blocked_count: int = 0,
    exposure_pct: Decimal = Decimal("0.00"),
    turnover_per_30d: Decimal | None = None,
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
    payoff_ratio: Decimal | None = None
    if wins and losses and gross_loss > 0:
        avg_win = gross_profit / Decimal(len(wins))
        avg_loss = gross_loss / Decimal(len(losses))
        if avg_loss > 0:
            payoff_ratio = (avg_win / avg_loss).quantize(_CENT, rounding=ROUND_HALF_UP)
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

    r_vals = [t.r_multiple for t in trades if t.r_multiple is not None]
    avg_r: Decimal | None = None
    expectancy_r: Decimal | None = None
    sqn: Decimal | None = None
    if r_vals:
        avg_r = (sum(r_vals, Decimal("0")) / Decimal(len(r_vals))).quantize(
            _R_DP, rounding=ROUND_HALF_UP
        )
        win_rs = [r for r in r_vals if r > 0]
        loss_rs = [r for r in r_vals if r <= 0]
        w_rate = Decimal(len(win_rs)) / Decimal(len(r_vals))
        l_rate = Decimal(len(loss_rs)) / Decimal(len(r_vals))
        avg_win_r = sum(win_rs, Decimal("0")) / Decimal(len(win_rs)) if win_rs else Decimal("0")
        avg_loss_r = (
            sum((abs(r) for r in loss_rs), Decimal("0")) / Decimal(len(loss_rs))
            if loss_rs
            else Decimal("0")
        )
        expectancy_r = (w_rate * avg_win_r - l_rate * avg_loss_r).quantize(
            _R_DP, rounding=ROUND_HALF_UP
        )
        if len(r_vals) >= 2:
            r_arr = np.array([float(r) for r in r_vals], dtype=float)
            std_r = float(np.std(r_arr, ddof=1))
            if std_r > 0:
                sqn = _d(math.sqrt(len(r_vals)) * float(np.mean(r_arr)) / std_r, quant="0.0001")

    resolved_swap = (
        total_swap_usd.quantize(_CENT)
        if total_swap_usd is not None
        else sum((t.swap_usd for t in trades), Decimal("0.00")).quantize(_CENT)
    )
    resolved_turnover = (
        turnover_per_30d.quantize(_CENT)
        if turnover_per_30d is not None
        else compute_turnover_per_30d(trades, equity_curve, bars_per_year=bars_per_year)
    )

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
        avg_r=avg_r,
        expectancy_r=expectancy_r,
        sqn=sqn,
        payoff_ratio=payoff_ratio,
        total_swap_usd=resolved_swap,
        skipped_risk_too_small_count=skipped_risk_too_small_count,
        spread_blocked_count=spread_blocked_count,
        exposure_pct=exposure_pct.quantize(_CENT),
        turnover_per_30d=resolved_turnover,
    )
