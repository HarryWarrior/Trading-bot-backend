"""Causal bar-by-bar simulator (T-1 signal -> T open execution, SL-before-TP pessimistic).

Pure clean-room ``advance()`` execution model:
- No future bars are ever visible when scheduling an order.
- A signal produced after close of bar ``t - 1`` can only execute at bar ``t`` open.
- If a single bar hits both Stop Loss and Take Profit, Stop Loss is ALWAYS evaluated first
  and ``intra_bar_ambiguous=True`` increments ``ambiguous_bars_count``.
- Break-even and monotonic trailing stops are evaluated strictly AFTER the intrabar exit
  check so updated stop-loss levels take effect starting on bar ``t + 1``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from backtester_service.domain.models import (
    BacktestConfig,
    Bar,
    CausalSignal,
    EquityPoint,
    ExecutionGuards,
    RiskConfig,
    SimulatedTrade,
    SymbolSpec,
)

_CENT = Decimal("0.01")
_PRICE_DP = Decimal("0.00001")
_R_DP = Decimal("0.0001")


def _money(val: Decimal) -> Decimal:
    return val.quantize(_CENT, rounding=ROUND_HALF_UP)


def _price(val: Decimal) -> Decimal:
    return val.quantize(_PRICE_DP, rounding=ROUND_HALF_UP)


def _r_quant(val: Decimal) -> Decimal:
    return val.quantize(_R_DP, rounding=ROUND_HALF_UP)


@dataclass
class _OpenPosition:
    side: str
    volume_lots: Decimal
    entry_time: datetime
    entry_price: Decimal
    sl: Decimal | None
    tp: Decimal | None
    initial_sl: Decimal | None
    initial_risk_usd: Decimal | None
    open_commission: Decimal
    close_commission: Decimal
    opened_bar_idx: int
    last_rollover_checked_at: datetime
    swap_usd: Decimal = Decimal("0.00")
    be_triggered_at: datetime | None = None


@dataclass(frozen=True)
class SimulationResult:
    trades: list[SimulatedTrade]
    equity_curve: list[EquityPoint]
    ambiguous_bars_count: int
    final_balance: Decimal
    skipped_risk_too_small_count: int = 0
    spread_blocked_count: int = 0
    total_swap_usd: Decimal = Decimal("0.00")
    exposure_pct: Decimal = Decimal("0.00")
    exposed_bars_count: int = 0


def _causal_atr_series(bars: list[Bar], period: int = 14) -> list[Decimal]:
    if not bars:
        return []
    trs: list[Decimal] = [bars[0].high - bars[0].low]
    for i in range(1, len(bars)):
        hi = bars[i].high
        lo = bars[i].low
        prev_c = bars[i - 1].close
        trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
    atrs: list[Decimal] = []
    window_sum = Decimal("0")
    for i, tr in enumerate(trs):
        window_sum += tr
        if i >= period:
            window_sum -= trs[i - period]
        denom = Decimal(min(i + 1, period))
        atrs.append(window_sum / denom)
    return atrs


def _in_utc_session(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    if start_hour > end_hour:
        return hour >= start_hour or hour < end_hour
    return True


def _rollover_events_between(
    prev_time: datetime, curr_time: datetime, rollover_hour_utc: int
) -> list[datetime]:
    prev_utc = prev_time.astimezone(UTC)
    curr_utc = curr_time.astimezone(UTC)
    if curr_utc <= prev_utc:
        return []
    events: list[datetime] = []
    day = prev_utc.date()
    end_day = curr_utc.date()
    while day <= end_day:
        roll_dt = datetime(day.year, day.month, day.day, rollover_hour_utc, 0, 0, tzinfo=UTC)
        if prev_utc < roll_dt <= curr_utc:
            events.append(roll_dt)
        day = day + timedelta(days=1)
    return events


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
    swap = _money(pos.swap_usd)
    net = gross + swap - total_comm
    # Caller already subtracted pos.open_commission from running balance at open.
    balance_delta = gross + swap - pos.close_commission
    r_mult = (
        _r_quant(net / pos.initial_risk_usd)
        if pos.initial_risk_usd is not None and pos.initial_risk_usd > 0
        else None
    )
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
        initial_sl=_price(pos.initial_sl) if pos.initial_sl is not None else None,
        final_sl=_price(pos.sl) if pos.sl is not None else None,
        initial_risk_usd=pos.initial_risk_usd,
        r_multiple=r_mult,
        swap_usd=swap,
        be_triggered_at=pos.be_triggered_at,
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


def _resolve_atr_value(pending: CausalSignal, atr_prev: Decimal) -> Decimal:
    raw_ctx_atr = pending.context.get("atr")
    if raw_ctx_atr is not None and raw_ctx_atr != "":
        try:
            return Decimal(raw_ctx_atr)
        except Exception:
            pass
    return atr_prev


def _resolve_sl_tp_distances(
    pending: CausalSignal,
    risk_config: RiskConfig | None,
    spec: SymbolSpec,
    atr_prev: Decimal,
) -> tuple[Decimal | None, Decimal | None]:
    if risk_config is None:
        return pending.sl_distance, pending.tp_distance

    atr_val = _resolve_atr_value(pending, atr_prev)

    sl_dist: Decimal | None = pending.sl_distance
    if risk_config.sl_mode == "pips" and risk_config.sl_pips is not None:
        sl_dist = risk_config.sl_pips * spec.pip_size
    elif (
        risk_config.sl_mode == "atr_multiple"
        and risk_config.sl_atr_mult is not None
        and atr_val > 0
    ):
        sl_dist = atr_val * risk_config.sl_atr_mult

    tp_dist: Decimal | None = pending.tp_distance
    if (
        risk_config.tp_mode == "rr_multiple"
        and risk_config.target_rr is not None
        and sl_dist is not None
        and sl_dist > 0
    ):
        tp_dist = sl_dist * risk_config.target_rr
    elif (
        risk_config.tp_mode == "atr_multiple"
        and risk_config.tp_atr_mult is not None
        and atr_val > 0
    ):
        tp_dist = atr_val * risk_config.tp_atr_mult
    elif risk_config.tp_mode == "pips" and risk_config.tp_pips is not None:
        tp_dist = risk_config.tp_pips * spec.pip_size

    return sl_dist, tp_dist


def _resolve_position_lots(
    pending: CausalSignal,
    risk_config: RiskConfig | None,
    spec: SymbolSpec,
    balance: Decimal,
    sl_dist: Decimal | None,
) -> Decimal | None:
    if risk_config is None:
        raw_lots = pending.volume_lots
    elif risk_config.sizing_mode == "fixed_lots":
        raw_lots = (
            risk_config.fixed_lots if risk_config.fixed_lots is not None else pending.volume_lots
        )
    elif risk_config.sizing_mode == "risk_pct_equity":
        pct = risk_config.risk_pct if risk_config.risk_pct is not None else Decimal("1.0")
        risk_budget = balance * pct / Decimal("100")
        if sl_dist is not None and sl_dist > 0:
            raw_lots = risk_budget / (sl_dist * spec.contract_size)
        else:
            raw_lots = pending.volume_lots
    else:  # risk_usd_fixed
        risk_budget = risk_config.risk_usd if risk_config.risk_usd is not None else Decimal("50.00")
        if sl_dist is not None and sl_dist > 0:
            raw_lots = risk_budget / (sl_dist * spec.contract_size)
        else:
            raw_lots = pending.volume_lots

    if raw_lots <= 0:
        return None
    floored = (raw_lots / spec.lot_step).to_integral_value(rounding=ROUND_DOWN) * spec.lot_step
    if floored < spec.min_lot:
        return None
    if floored > spec.max_lot:
        floored = (spec.max_lot / spec.lot_step).to_integral_value(
            rounding=ROUND_DOWN
        ) * spec.lot_step
    return floored


def _is_entry_blocked_by_guards(
    bar: Bar,
    guards: ExecutionGuards | None,
    config: BacktestConfig,
    spec: SymbolSpec,
    sl_dist: Decimal | None,
) -> tuple[bool, bool]:
    """Return ``(session_blocked, spread_blocked)``."""
    if guards is None:
        return False, False

    if guards.session_start_utc is not None and guards.session_end_utc is not None:
        hour = bar.time.astimezone(UTC).hour
        if not _in_utc_session(hour, guards.session_start_utc, guards.session_end_utc):
            return True, False

    if config.apply_spread_guards_at_base_spread:
        guard_pts = (
            bar.spread_points
            if bar.spread_points > 0
            else (
                config.base_spread_points
                if config.base_spread_points is not None
                else config.spread_points
            )
        )
        spread_px = Decimal(guard_pts) * spec.tick_size
    else:
        guard_pts = bar.spread_points if bar.spread_points > 0 else config.spread_points
        spread_px = Decimal(guard_pts) * spec.tick_size * config.spread_multiplier

    spread_pips = spread_px / spec.pip_size if spec.pip_size > 0 else Decimal("0")
    if guards.max_spread_pips is not None and spread_pips > guards.max_spread_pips:
        return False, True

    if sl_dist is not None and sl_dist > 0 and spec.pip_size > 0:
        sl_pips = sl_dist / spec.pip_size
        if sl_pips > 0 and (spread_pips / sl_pips) > guards.max_spread_to_sl_ratio:
            return False, True

    return False, False


def _apply_rollover_swaps(pos: _OpenPosition, bar: Bar, spec: SymbolSpec) -> Decimal:
    events = _rollover_events_between(
        pos.last_rollover_checked_at, bar.time, spec.rollover_hour_utc
    )
    added = Decimal("0.00")
    if events:
        nightly = (
            spec.swap_long_per_lot_night if pos.side == "BUY" else spec.swap_short_per_lot_night
        )
        for roll_dt in events:
            mult = Decimal("3") if roll_dt.weekday() == spec.triple_swap_weekday else Decimal("1")
            delta = _money(nightly * pos.volume_lots * mult)
            pos.swap_usd += delta
            added += delta
    pos.last_rollover_checked_at = bar.time.astimezone(UTC)
    return added


def _update_be_and_trailing(
    pos: _OpenPosition,
    bar: Bar,
    risk_config: RiskConfig | None,
    spec: SymbolSpec,
    atr_curr: Decimal,
) -> None:
    """Strictly causal post-bar SL tightening (takes effect on bar k + 1)."""
    if risk_config is None:
        return

    # 1. Break-even trigger
    if (
        risk_config.be_trigger_r is not None
        and pos.be_triggered_at is None
        and pos.initial_sl is not None
    ):
        risk_dist = abs(pos.entry_price - pos.initial_sl)
        if risk_dist > 0:
            favorable_px = bar.high if pos.side == "BUY" else bar.low
            favorable_move = (
                favorable_px - pos.entry_price
                if pos.side == "BUY"
                else pos.entry_price - favorable_px
            )
            if (favorable_move / risk_dist) >= risk_config.be_trigger_r:
                offset = risk_config.be_offset_pips * spec.pip_size
                candidate_be = (
                    pos.entry_price + offset if pos.side == "BUY" else pos.entry_price - offset
                )
                candidate_be = _price(candidate_be)
                if pos.side == "BUY":
                    if pos.sl is None or candidate_be > pos.sl:
                        pos.sl = candidate_be
                else:
                    if pos.sl is None or candidate_be < pos.sl:
                        pos.sl = candidate_be
                pos.be_triggered_at = bar.time

    # 2. Monotonic trailing stop
    if risk_config.trail_mode == "atr" and risk_config.trail_atr_mult is not None and atr_curr > 0:
        trail_dist = atr_curr * risk_config.trail_atr_mult
        if pos.side == "BUY":
            candidate = _price(bar.close - trail_dist)
            if pos.sl is None or candidate > pos.sl:
                pos.sl = candidate
        else:
            candidate = _price(bar.close + trail_dist)
            if pos.sl is None or candidate < pos.sl:
                pos.sl = candidate
    elif (
        risk_config.trail_mode == "r_multiple"
        and risk_config.trail_r_mult is not None
        and pos.initial_sl is not None
    ):
        risk_dist = abs(pos.entry_price - pos.initial_sl)
        if risk_dist > 0:
            trail_dist = risk_dist * risk_config.trail_r_mult
            if pos.side == "BUY":
                candidate = _price(bar.close - trail_dist)
                if pos.sl is None or candidate > pos.sl:
                    pos.sl = candidate
            else:
                candidate = _price(bar.close + trail_dist)
                if pos.sl is None or candidate < pos.sl:
                    pos.sl = candidate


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
    atrs = _causal_atr_series(bars, period=14)

    balance = _money(config.initial_balance)
    peak_equity = balance
    pos: _OpenPosition | None = None
    pending: CausalSignal | None = None
    trades: list[SimulatedTrade] = []
    equity_curve: list[EquityPoint] = []
    ambiguous_count = 0
    skipped_risk_too_small_count = 0
    spread_blocked_count = 0
    total_swap_usd = Decimal("0.00")
    exposed_bars_count = 0

    for idx, bar in enumerate(bars):
        exposed_this_bar = pos is not None

        # 1. Execute signal generated at t - 1 close at bar t open.
        if pending is not None:
            pending_exit_long = pending.exit_long or pending.context.get("exit_long") == "true"
            pending_exit_short = pending.exit_short or pending.context.get("exit_short") == "true"
            desired = pending.desired_side if pending.desired_side in ("BUY", "SELL") else None

            if pos is not None and (
                (pos.side == "BUY" and (pending_exit_long or desired == "SELL"))
                or (pos.side == "SELL" and (pending_exit_short or desired == "BUY"))
            ):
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

            if pos is None and desired in ("BUY", "SELL"):
                atr_prev = atrs[idx - 1] if idx > 0 else atrs[0]
                atr_val = _resolve_atr_value(pending, atr_prev)
                if (
                    config.risk_config is not None
                    and config.risk_config.sl_mode == "atr_multiple"
                    and atr_val <= 0
                ):
                    skipped_risk_too_small_count += 1
                else:
                    sl_dist, tp_dist = _resolve_sl_tp_distances(
                        pending, config.risk_config, spec, atr_prev
                    )
                    session_blocked, spread_blocked = _is_entry_blocked_by_guards(
                        bar, config.execution_guards, config, spec, sl_dist
                    )
                    if spread_blocked:
                        spread_blocked_count += 1
                    elif not session_blocked:
                        lots = _resolve_position_lots(
                            pending, config.risk_config, spec, balance, sl_dist
                        )
                        if lots is None:
                            if pending.volume_lots > 0 or config.risk_config is not None:
                                skipped_risk_too_small_count += 1
                        else:
                            entry_px = (
                                bar.open + half_spread + slippage
                                if desired == "BUY"
                                else bar.open - half_spread - slippage
                            )
                            sl = None
                            initial_risk_usd = None
                            if sl_dist is not None and sl_dist > 0:
                                sl = entry_px - sl_dist if desired == "BUY" else entry_px + sl_dist
                                initial_risk_usd = _money(sl_dist * lots * spec.contract_size)
                            tp = None
                            if tp_dist is not None and tp_dist > 0:
                                tp = entry_px + tp_dist if desired == "BUY" else entry_px - tp_dist
                            round_turn_comm = _money(config.commission_per_lot * lots)
                            open_comm = _money(round_turn_comm / Decimal("2"))
                            close_comm = round_turn_comm - open_comm
                            balance = _money(balance - open_comm)
                            pos = _OpenPosition(
                                side=desired,
                                volume_lots=lots,
                                entry_time=bar.time,
                                entry_price=entry_px,
                                sl=sl,
                                tp=tp,
                                initial_sl=sl,
                                initial_risk_usd=initial_risk_usd,
                                open_commission=open_comm,
                                close_commission=close_comm,
                                opened_bar_idx=idx,
                                last_rollover_checked_at=bar.time.astimezone(UTC),
                            )
                            exposed_this_bar = True

        # 2. Check intra-bar SL/TP exits (SL always checked before TP using SL entering bar k).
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

        # 3. Rollover swap & post-bar BE/trailing strictly AFTER intrabar exit check.
        if pos is not None:
            total_swap_usd += _apply_rollover_swaps(pos, bar, spec)
            if idx < len(bars) - 1:
                atr_curr = atrs[idx]
                raw_ctx_atr = signals[idx].context.get("atr")
                if raw_ctx_atr:
                    try:
                        parsed = Decimal(raw_ctx_atr)
                        if parsed > 0:
                            atr_curr = parsed
                    except Exception:
                        pass
                _update_be_and_trailing(pos, bar, config.risk_config, spec, atr_curr)

        # 4. Close any remaining position on final bar so ledger has zero unrealized residual.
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

        if exposed_this_bar:
            exposed_bars_count += 1

        # 5. Record bar-close mark-to-market equity & drawdown.
        unrealized = (
            _money(_mark_to_market_pnl(pos, bar.close, spec.contract_size) + pos.swap_usd)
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

        # 6. Latch signal at close of bar t -> executes at open of bar t + 1.
        pending = signals[idx]

    exposure_pct = _money(Decimal(exposed_bars_count) / Decimal(len(bars)) * Decimal("100"))
    return SimulationResult(
        trades=trades,
        equity_curve=equity_curve,
        ambiguous_bars_count=ambiguous_count,
        final_balance=balance,
        skipped_risk_too_small_count=skipped_risk_too_small_count,
        spread_blocked_count=spread_blocked_count,
        total_swap_usd=_money(total_swap_usd),
        exposure_pct=exposure_pct,
        exposed_bars_count=exposed_bars_count,
    )
