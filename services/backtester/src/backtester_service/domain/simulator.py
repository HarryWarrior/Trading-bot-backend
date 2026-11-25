"""Causal bar-by-bar simulator (T-1 signal -> T open execution, SL-before-TP pessimistic).

Pure clean-room ``advance()`` execution model:
- No future bars are ever visible when scheduling an order.
- A signal produced after close of bar ``t - 1`` can only execute at bar ``t`` open.
- If a single bar hits both Stop Loss and Take Profit, Stop Loss is ALWAYS evaluated first
  and ``intra_bar_ambiguous=True`` increments ``ambiguous_bars_count``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from backtester_service.domain.models import (
    BacktestConfig,
    Bar,
    CausalSignal,
    EquityPoint,
    SimulatedTrade,
)

_CENT = Decimal("0.01")
_PRICE_DP = Decimal("0.00001")


def _money(val: Decimal) -> Decimal:
    return val.quantize(_CENT, rounding=ROUND_HALF_UP)


def _price(val: Decimal) -> Decimal:
    return val.quantize(_PRICE_DP, rounding=ROUND_HALF_UP)


@dataclass
class _OpenPosition:
    side: str
    volume_lots: Decimal
    entry_time: datetime
    entry_price: Decimal
    sl: Decimal | None
    tp: Decimal | None
    open_commission: Decimal
    close_commission: Decimal
    opened_bar_idx: int


@dataclass(frozen=True)
class SimulationResult:
    trades: list[SimulatedTrade]
    equity_curve: list[EquityPoint]
    ambiguous_bars_count: int
    final_balance: Decimal


def _mark_to_market_pnl(pos: _OpenPosition, mark_price: Decimal, contract_size: Decimal) -> Decimal:
    diff = mark_price - pos.entry_price if pos.side == "BUY" else pos.entry_price - mark_price
    return diff * pos.volume_lots * contract_size


def _close_position(
    pos: _OpenPosition,
    *,
    trade_number: int,
    symbol: str,
    exit_time: datetime,
    exit_price: Decimal,
    exit_reason: str,
    contract_size: Decimal,
    intra_bar_ambiguous: bool,
) -> tuple[SimulatedTrade, Decimal]:
    gross = _money(_mark_to_market_pnl(pos, exit_price, contract_size))
    total_comm = _money(pos.open_commission + pos.close_commission)
    net = gross - total_comm
    # Caller already subtracted pos.open_commission from running balance at open.
    balance_delta = gross - pos.close_commission
    trade = SimulatedTrade(
        trade_number=trade_number,
        symbol=symbol,
        side=pos.side,
        volume_lots=pos.volume_lots,
        entry_time=pos.entry_time,
        entry_price=_price(pos.entry_price),
        exit_time=exit_time,
        exit_price=_price(exit_price),
        sl=_price(pos.sl) if pos.sl is not None else None,
        tp=_price(pos.tp) if pos.tp is not None else None,
        exit_reason=exit_reason,
        gross_pnl=gross,
        commission=total_comm,
        net_pnl=net,
        intra_bar_ambiguous=intra_bar_ambiguous,
    )
    return trade, balance_delta


def _evaluate_intrabar_exit(
    pos: _OpenPosition,
    bar: Bar,
    *,
    bar_idx: int,
    slippage: Decimal,
) -> tuple[Decimal, str, bool] | None:
    """Check SL before TP pessimistically. Return ``(exit_price, reason, ambiguous)`` or None."""
    if pos.side == "BUY":
        sl_hit = pos.sl is not None and bar.low <= pos.sl
        tp_hit = pos.tp is not None and bar.high >= pos.tp
        if sl_hit:
            base = (
                min(bar.open, pos.sl)  # type: ignore[arg-type]
                if bar_idx > pos.opened_bar_idx
                else pos.sl
            )
            return base - slippage, "SL", bool(tp_hit)  # type: ignore[operator]
        if tp_hit:
            base = (
                max(bar.open, pos.tp)  # type: ignore[arg-type]
                if bar_idx > pos.opened_bar_idx
                else pos.tp
            )
            return base, "TP", False
        return None

    sl_hit = pos.sl is not None and bar.high >= pos.sl
    tp_hit = pos.tp is not None and bar.low <= pos.tp
    if sl_hit:
        base = (
            max(bar.open, pos.sl)  # type: ignore[arg-type]
            if bar_idx > pos.opened_bar_idx
            else pos.sl
        )
        return base + slippage, "SL", bool(tp_hit)  # type: ignore[operator]
    if tp_hit:
        base = (
            min(bar.open, pos.tp)  # type: ignore[arg-type]
            if bar_idx > pos.opened_bar_idx
            else pos.tp
        )
        return base, "TP", False
    return None


def run_causal_simulation(
    bars: list[Bar],
    signals: list[CausalSignal],
    config: BacktestConfig,
) -> SimulationResult:
    """Execute bars sequentially with ``advance()`` causality (signal at t-1 -> fill at t open)."""
    if len(bars) != len(signals):
        raise ValueError("signals length must equal bars length")
    if not bars:
        return SimulationResult(
            trades=[],
            equity_curve=[],
            ambiguous_bars_count=0,
            final_balance=config.initial_balance,
        )

    spec = config.resolved_spec()
    spread = Decimal(config.spread_points) * spec.point
    half_spread = spread / Decimal("2")
    slippage = Decimal(config.slippage_points) * spec.point

    balance = _money(config.initial_balance)
    peak_equity = balance
    pos: _OpenPosition | None = None
    pending: CausalSignal | None = None
    trades: list[SimulatedTrade] = []
    equity_curve: list[EquityPoint] = []
    ambiguous_count = 0

    for idx, bar in enumerate(bars):
        # 1. Execute signal generated at t - 1 close at bar t open.
        if pending is not None and pending.desired_side in ("BUY", "SELL"):
            desired = pending.desired_side
            if pos is not None and desired != pos.side:
                exit_px = (
                    bar.open - half_spread - slippage
                    if pos.side == "BUY"
                    else bar.open + half_spread + slippage
                )
                trade, delta = _close_position(
                    pos,
                    trade_number=len(trades) + 1,
                    symbol=config.symbol.upper(),
                    exit_time=bar.time,
                    exit_price=exit_px,
                    exit_reason="SIGNAL",
                    contract_size=spec.contract_size,
                    intra_bar_ambiguous=False,
                )
                balance = _money(balance + delta)
                trades.append(trade)
                pos = None

            if pos is None and desired in ("BUY", "SELL") and pending.volume_lots > 0:
                entry_px = (
                    bar.open + half_spread + slippage
                    if desired == "BUY"
                    else bar.open - half_spread - slippage
                )
                sl = None
                if pending.sl_distance is not None and pending.sl_distance > 0:
                    sl = (
                        entry_px - pending.sl_distance
                        if desired == "BUY"
                        else entry_px + pending.sl_distance
                    )
                tp = None
                if pending.tp_distance is not None and pending.tp_distance > 0:
                    tp = (
                        entry_px + pending.tp_distance
                        if desired == "BUY"
                        else entry_px - pending.tp_distance
                    )
                round_turn_comm = _money(config.commission_per_lot * pending.volume_lots)
                open_comm = _money(round_turn_comm / Decimal("2"))
                close_comm = round_turn_comm - open_comm
                balance = _money(balance - open_comm)
                pos = _OpenPosition(
                    side=desired,
                    volume_lots=pending.volume_lots,
                    entry_time=bar.time,
                    entry_price=entry_px,
                    sl=sl,
                    tp=tp,
                    open_commission=open_comm,
                    close_commission=close_comm,
                    opened_bar_idx=idx,
                )

        # 2. Check intra-bar SL/TP exits (SL always checked before TP).
        if pos is not None:
            outcome = _evaluate_intrabar_exit(pos, bar, bar_idx=idx, slippage=slippage)
            if outcome is not None:
                exit_px, exit_reason, ambiguous = outcome
                if ambiguous:
                    ambiguous_count += 1
                trade, delta = _close_position(
                    pos,
                    trade_number=len(trades) + 1,
                    symbol=config.symbol.upper(),
                    exit_time=bar.time,
                    exit_price=exit_px,
                    exit_reason=exit_reason,
                    contract_size=spec.contract_size,
                    intra_bar_ambiguous=ambiguous,
                )
                balance = _money(balance + delta)
                trades.append(trade)
                pos = None

        # 3. Close any remaining position on final bar so ledger has zero unrealized residual.
        if idx == len(bars) - 1 and pos is not None:
            exit_px = bar.close - half_spread if pos.side == "BUY" else bar.close + half_spread
            trade, delta = _close_position(
                pos,
                trade_number=len(trades) + 1,
                symbol=config.symbol.upper(),
                exit_time=bar.time,
                exit_price=exit_px,
                exit_reason="END_OF_BACKTEST",
                contract_size=spec.contract_size,
                intra_bar_ambiguous=False,
            )
            balance = _money(balance + delta)
            trades.append(trade)
            pos = None

        # 4. Record bar-close mark-to-market equity & drawdown.
        unrealized = (
            _money(_mark_to_market_pnl(pos, bar.close, spec.contract_size))
            if pos is not None
            else Decimal("0.00")
        )
        equity = balance + unrealized
        if equity > peak_equity:
            peak_equity = equity
        dd_pct = (
            _money(((peak_equity - equity) / peak_equity) * Decimal("100"))
            if peak_equity > 0
            else Decimal("0.00")
        )
        equity_curve.append(
            EquityPoint(time=bar.time, balance=balance, equity=equity, drawdown_pct=dd_pct)
        )

        # 5. Latch signal at close of bar t -> executes at open of bar t + 1.
        pending = signals[idx]

    return SimulationResult(
        trades=trades,
        equity_curve=equity_curve,
        ambiguous_bars_count=ambiguous_count,
        final_balance=balance,
    )
