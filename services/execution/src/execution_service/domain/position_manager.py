"""Pure Decimal Break-Even and monotonic ATR/R-multiple trailing stop management."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal

from execution_service.domain.models import BarData, QuoteData
from execution_service.domain.sizing import RiskConfig


@dataclass(frozen=True)
class PositionManagementState:
    deployment_id: str
    position_ticket: int
    symbol: str
    side: str
    entry_price: Decimal
    initial_sl: Decimal | None
    initial_risk_dist: Decimal | None
    current_sl: Decimal | None
    current_tp: Decimal | None
    be_triggered: bool = False
    be_triggered_at: datetime | None = None
    last_modify_command_id: str | None = None
    tick_value: Decimal | None = None
    tick_size: Decimal | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class PositionManagementDecision:
    should_modify: bool
    new_sl: Decimal | None
    new_tp: Decimal | None
    reason: str
    updated_state: PositionManagementState


def _snap_half_up(price: Decimal, tick_size: Decimal) -> Decimal:
    if tick_size <= 0:
        return price
    steps = (price / tick_size).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return (steps * tick_size).quantize(tick_size)


def _snap_down(price: Decimal, tick_size: Decimal) -> Decimal:
    if tick_size <= 0:
        return price
    steps = (price / tick_size).to_integral_value(rounding=ROUND_DOWN)
    return (steps * tick_size).quantize(tick_size)


def _snap_up(price: Decimal, tick_size: Decimal) -> Decimal:
    if tick_size <= 0:
        return price
    steps = (price / tick_size).to_integral_value(rounding=ROUND_UP)
    return (steps * tick_size).quantize(tick_size)


def evaluate_position_management(
    *,
    state: PositionManagementState,
    risk_config: RiskConfig | None,
    latest_bar: BarData | None,
    atr_curr: Decimal,
    quote: QuoteData,
    pip_size: Decimal,
    now: datetime,
) -> PositionManagementDecision:
    """Compute monotonic SL tightening (Break-Even + trailing) respecting MT5 stops_level."""
    if risk_config is None:
        return PositionManagementDecision(
            should_modify=False,
            new_sl=None,
            new_tp=None,
            reason="no_risk_config",
            updated_state=state,
        )

    side = state.side.strip().upper()
    tick_size = (
        quote.tick_size if quote.tick_size is not None and quote.tick_size > 0 else quote.point
    )

    # Check MT5 freeze_level before proposing any SL modification.
    if quote.freeze_level > 0 and state.current_sl is not None and tick_size > 0:
        freeze_dist = Decimal(quote.freeze_level) * tick_size
        market_ref = quote.bid if side == "BUY" else quote.ask
        if abs(market_ref - state.current_sl) <= freeze_dist:
            return PositionManagementDecision(
                should_modify=False,
                new_sl=None,
                new_tp=None,
                reason="freeze_level_blocked",
                updated_state=state,
            )

    risk_dist = state.initial_risk_dist
    if (risk_dist is None or risk_dist <= 0) and state.initial_sl is not None:
        risk_dist = abs(state.entry_price - state.initial_sl)

    candidate_sl: Decimal | None = None
    be_triggered = state.be_triggered
    be_triggered_at = state.be_triggered_at
    reasons: list[str] = []

    # 1. Break-even trigger
    if (
        risk_config.be_trigger_r is not None
        and not be_triggered
        and risk_dist is not None
        and risk_dist > 0
    ):
        if side == "BUY":
            favorable_px = max(quote.bid, latest_bar.high) if latest_bar is not None else quote.bid
            favorable_move = favorable_px - state.entry_price
        else:
            favorable_px = min(quote.ask, latest_bar.low) if latest_bar is not None else quote.ask
            favorable_move = state.entry_price - favorable_px

        if (favorable_move / risk_dist) >= risk_config.be_trigger_r:
            offset = risk_config.be_offset_pips * pip_size
            raw_be = state.entry_price + offset if side == "BUY" else state.entry_price - offset
            candidate_sl = _snap_half_up(raw_be, tick_size)
            be_triggered = True
            be_triggered_at = now
            reasons.append("break_even")

    # 2. Trailing stop (ATR or R-multiple)
    trail_candidate: Decimal | None = None
    if risk_config.trail_mode == "atr" and risk_config.trail_atr_mult is not None and atr_curr > 0:
        trail_dist = atr_curr * risk_config.trail_atr_mult
        raw_trail = quote.bid - trail_dist if side == "BUY" else quote.ask + trail_dist
        trail_candidate = _snap_half_up(raw_trail, tick_size)
        reasons.append("atr_trail")
    elif (
        risk_config.trail_mode == "r_multiple"
        and risk_config.trail_r_mult is not None
        and risk_dist is not None
        and risk_dist > 0
    ):
        trail_dist = risk_dist * risk_config.trail_r_mult
        raw_trail = quote.bid - trail_dist if side == "BUY" else quote.ask + trail_dist
        trail_candidate = _snap_half_up(raw_trail, tick_size)
        reasons.append("r_trail")

    if trail_candidate is not None:
        if candidate_sl is None:
            candidate_sl = trail_candidate
        elif side == "BUY":
            candidate_sl = max(candidate_sl, trail_candidate)
        else:
            candidate_sl = min(candidate_sl, trail_candidate)

    if candidate_sl is None:
        return PositionManagementDecision(
            should_modify=False,
            new_sl=None,
            new_tp=None,
            reason="no_trigger",
            updated_state=state,
        )

    # 3. Clamp to MT5 stops_level so broker does not reject SL too close to market.
    min_stop_dist = Decimal(max(0, quote.stops_level)) * tick_size
    if side == "BUY":
        max_allowed = _snap_down(quote.bid - min_stop_dist, tick_size)
        if candidate_sl > max_allowed:
            candidate_sl = max_allowed
        # Ensure SL stays strictly below current bid
        if candidate_sl >= quote.bid:
            return PositionManagementDecision(
                should_modify=False,
                new_sl=None,
                new_tp=None,
                reason="invalid_sl_above_bid",
                updated_state=state,
            )
        strictly_better = state.current_sl is None or candidate_sl > state.current_sl + tick_size
    else:
        min_allowed = _snap_up(quote.ask + min_stop_dist, tick_size)
        if candidate_sl < min_allowed:
            candidate_sl = min_allowed
        if candidate_sl <= quote.ask:
            return PositionManagementDecision(
                should_modify=False,
                new_sl=None,
                new_tp=None,
                reason="invalid_sl_below_ask",
                updated_state=state,
            )
        strictly_better = state.current_sl is None or candidate_sl < state.current_sl - tick_size

    if not strictly_better:
        return PositionManagementDecision(
            should_modify=False,
            new_sl=None,
            new_tp=None,
            reason="not_strictly_better",
            updated_state=state,
        )

    next_state = replace(
        state,
        current_sl=candidate_sl,
        be_triggered=be_triggered,
        be_triggered_at=be_triggered_at,
        updated_at=now,
    )
    return PositionManagementDecision(
        should_modify=True,
        new_sl=candidate_sl,
        new_tp=state.current_tp,
        reason="+".join(reasons) if reasons else "sl_tighten",
        updated_state=next_state,
    )
