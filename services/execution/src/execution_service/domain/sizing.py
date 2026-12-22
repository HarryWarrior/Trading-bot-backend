"""Pure Decimal risk sizing, SL/TP resolution, and ExecutionGuards parity (Spec 010)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Literal

from execution_service.domain.models import BarData, QuoteData


@dataclass(frozen=True)
class RiskConfig:
    sl_mode: Literal["atr_multiple", "pips"] = "atr_multiple"
    sl_atr_mult: Decimal | None = Decimal("1.5")
    sl_pips: Decimal | None = None
    tp_mode: Literal["rr_multiple", "atr_multiple", "pips"] = "rr_multiple"
    target_rr: Decimal | None = Decimal("2.0")
    tp_atr_mult: Decimal | None = None
    tp_pips: Decimal | None = None
    sizing_mode: Literal["fixed_lots", "risk_pct_equity", "risk_usd_fixed"] = "fixed_lots"
    fixed_lots: Decimal | None = Decimal("0.10")
    risk_pct: Decimal | None = None
    risk_usd: Decimal | None = None
    be_trigger_r: Decimal | None = None
    be_offset_pips: Decimal = Decimal("0")
    trail_mode: Literal["none", "atr", "r_multiple"] = "none"
    trail_atr_mult: Decimal | None = None
    trail_r_mult: Decimal | None = None


@dataclass(frozen=True)
class ExecutionGuards:
    session_start_utc: int | None = None
    session_end_utc: int | None = None
    max_spread_pips: Decimal | None = None
    max_spread_to_sl_ratio: Decimal = Decimal("0.15")


@dataclass(frozen=True)
class VolumeResult:
    volume_lots: Decimal | None
    status: Literal["OK", "SKIPPED_RISK_TOO_SMALL", "SKIPPED_INVALID"]
    reason: str
    clamped_to_min_lot: bool = False
    clamped_to_max: bool = False


@dataclass(frozen=True)
class GuardEvaluation:
    allowed: bool
    reason: str
    spread_pips: Decimal


def resolve_pip_size(
    symbol: str, point: Decimal, explicit_pip_size: Decimal | None = None
) -> Decimal:
    """Resolve pip size consistently with Spec 010 SymbolSpec rules."""
    if explicit_pip_size is not None and explicit_pip_size > 0:
        return explicit_pip_size
    upper = symbol.strip().upper()
    if "JPY" in upper or "XAU" in upper or "GOLD" in upper:
        return max(Decimal("0.01"), point)
    if point >= Decimal("0.001"):
        return point if point >= Decimal("0.01") else Decimal("0.01")
    return Decimal("0.0001")


def causal_atr(bars: Sequence[BarData], period: int = 14) -> Decimal:
    """Compute causal SMA-of-True-Range ATR(period) matching Spec 010 simulator."""
    if not bars:
        return Decimal("0")
    trs: list[Decimal] = [bars[0].high - bars[0].low]
    for i in range(1, len(bars)):
        hi = bars[i].high
        lo = bars[i].low
        prev_c = bars[i - 1].close
        trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
    window = trs[-max(1, period) :]
    return sum(window, Decimal("0")) / Decimal(len(window))


def resolve_sl_tp_distances(
    risk_config: RiskConfig | None,
    *,
    atr: Decimal,
    pip_size: Decimal,
    fallback_sl_dist: Decimal | None = None,
    fallback_tp_dist: Decimal | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """Resolve SL and TP price distances from RiskConfig with strategy fallback."""
    if risk_config is None:
        return fallback_sl_dist, fallback_tp_dist

    sl_dist = fallback_sl_dist
    if risk_config.sl_mode == "pips" and risk_config.sl_pips is not None:
        sl_dist = risk_config.sl_pips * pip_size
    elif risk_config.sl_mode == "atr_multiple" and risk_config.sl_atr_mult is not None and atr > 0:
        sl_dist = atr * risk_config.sl_atr_mult

    tp_dist = fallback_tp_dist
    if (
        risk_config.tp_mode == "rr_multiple"
        and risk_config.target_rr is not None
        and sl_dist is not None
        and sl_dist > 0
    ):
        tp_dist = sl_dist * risk_config.target_rr
    elif risk_config.tp_mode == "atr_multiple" and risk_config.tp_atr_mult is not None and atr > 0:
        tp_dist = atr * risk_config.tp_atr_mult
    elif risk_config.tp_mode == "pips" and risk_config.tp_pips is not None:
        tp_dist = risk_config.tp_pips * pip_size

    return sl_dist, tp_dist


def quantize_price(price: Decimal, tick_size: Decimal) -> Decimal:
    """Round price to the nearest broker tick increment."""
    if tick_size <= 0:
        return price
    steps = (price / tick_size).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return (
        (steps * tick_size).normalize() if tick_size == tick_size.normalize() else steps * tick_size
    )


def compute_sl_tp_prices(
    *,
    side: str,
    entry_price: Decimal,
    sl_distance: Decimal | None,
    tp_distance: Decimal | None,
    tick_size: Decimal,
) -> tuple[Decimal | None, Decimal | None]:
    """Convert SL/TP distances into tick-aligned price levels."""
    clean_side = side.strip().upper()
    sl_price: Decimal | None = None
    tp_price: Decimal | None = None

    def _snap(val: Decimal) -> Decimal:
        if tick_size <= 0:
            return val
        steps = (val / tick_size).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return (steps * tick_size).quantize(tick_size)

    if sl_distance is not None and sl_distance > 0:
        raw_sl = entry_price - sl_distance if clean_side == "BUY" else entry_price + sl_distance
        sl_price = _snap(raw_sl)
    if tp_distance is not None and tp_distance > 0:
        raw_tp = entry_price + tp_distance if clean_side == "BUY" else entry_price - tp_distance
        tp_price = _snap(raw_tp)
    return sl_price, tp_price


def compute_order_volume(
    risk_config: RiskConfig | None,
    *,
    quote: QuoteData,
    account_equity: Decimal,
    sl_distance: Decimal | None,
    fallback_lots: Decimal = Decimal("0.10"),
    max_position_lots: Decimal | None = None,
    allow_min_lot_floor_override: bool = False,
    require_tick_value: bool = False,
) -> VolumeResult:
    """Compute step-aligned lot size from RiskConfig and live MT5 tick_value/tick_size."""
    tick_size = (
        quote.tick_size if quote.tick_size is not None and quote.tick_size > 0 else quote.point
    )
    if require_tick_value and (quote.tick_value is None or quote.tick_value <= 0):
        return VolumeResult(
            volume_lots=None,
            status="SKIPPED_INVALID",
            reason="Broker quote tick_value is required and must be positive in LIVE mode",
        )
    tick_value = (
        quote.tick_value
        if quote.tick_value is not None and quote.tick_value > 0
        else tick_size * quote.contract_size
    )

    if risk_config is None:
        raw_lots = fallback_lots
    elif risk_config.sizing_mode == "fixed_lots":
        raw_lots = risk_config.fixed_lots if risk_config.fixed_lots is not None else fallback_lots
    else:
        if risk_config.sizing_mode == "risk_pct_equity":
            pct = risk_config.risk_pct if risk_config.risk_pct is not None else Decimal("1.0")
            risk_budget = account_equity * pct / Decimal("100")
        else:
            risk_budget = (
                risk_config.risk_usd if risk_config.risk_usd is not None else Decimal("50.00")
            )

        if sl_distance is None or sl_distance <= 0 or tick_size <= 0 or tick_value <= 0:
            return VolumeResult(
                volume_lots=None,
                status="SKIPPED_INVALID",
                reason="Cannot size risk-based order without positive SL distance and tick_value",
            )
        sl_ticks = sl_distance / tick_size
        loss_per_lot_usd = sl_ticks * tick_value
        if loss_per_lot_usd <= 0:
            return VolumeResult(
                volume_lots=None,
                status="SKIPPED_INVALID",
                reason="Computed loss per lot is non-positive",
            )
        raw_lots = risk_budget / loss_per_lot_usd

    if raw_lots <= 0:
        return VolumeResult(
            volume_lots=None,
            status="SKIPPED_RISK_TOO_SMALL",
            reason="Raw order volume is non-positive",
        )

    step = quote.volume_step if quote.volume_step > 0 else Decimal("0.01")
    floored = (raw_lots / step).to_integral_value(rounding=ROUND_DOWN) * step
    clamped_min = False
    clamped_max = False

    if floored < quote.volume_min:
        if not allow_min_lot_floor_override:
            return VolumeResult(
                volume_lots=None,
                status="SKIPPED_RISK_TOO_SMALL",
                reason=(
                    f"Computed volume {floored} lots is below broker minimum {quote.volume_min}"
                ),
            )
        floored = quote.volume_min
        clamped_min = True

    effective_max = quote.volume_max
    if max_position_lots is not None and max_position_lots < effective_max:
        effective_max = max_position_lots

    if floored > effective_max:
        capped = (effective_max / step).to_integral_value(rounding=ROUND_DOWN) * step
        if capped < quote.volume_min:
            return VolumeResult(
                volume_lots=None,
                status="SKIPPED_RISK_TOO_SMALL",
                reason=f"Max position cap {effective_max} is below broker minimum {quote.volume_min}",
            )
        floored = capped
        clamped_max = True

    return VolumeResult(
        volume_lots=floored,
        status="OK",
        reason="ok",
        clamped_to_min_lot=clamped_min,
        clamped_to_max=clamped_max,
    )


def _in_utc_session(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    if start_hour > end_hour:
        return hour >= start_hour or hour < end_hour
    return True


def evaluate_execution_guards(
    guards: ExecutionGuards | None,
    *,
    quote: QuoteData,
    bar_time: datetime,
    sl_distance: Decimal | None,
    pip_size: Decimal,
) -> GuardEvaluation:
    """Evaluate session window and live spread guards matching Spec 010."""
    spread_px = max(Decimal("0"), quote.ask - quote.bid)
    spread_pips = spread_px / pip_size if pip_size > 0 else Decimal("0")

    if guards is None:
        return GuardEvaluation(allowed=True, reason="ok", spread_pips=spread_pips)

    if guards.session_start_utc is not None and guards.session_end_utc is not None:
        utc_hour = bar_time.astimezone(UTC).hour if bar_time.tzinfo is not None else bar_time.hour
        if not _in_utc_session(utc_hour, guards.session_start_utc, guards.session_end_utc):
            return GuardEvaluation(
                allowed=False,
                reason="SESSION_BLOCKED",
                spread_pips=spread_pips,
            )

    if guards.max_spread_pips is not None and spread_pips > guards.max_spread_pips:
        return GuardEvaluation(
            allowed=False,
            reason="MAX_SPREAD_EXCEEDED",
            spread_pips=spread_pips,
        )

    if sl_distance is not None and sl_distance > 0 and pip_size > 0:
        sl_pips = sl_distance / pip_size
        if sl_pips > 0 and (spread_pips / sl_pips) > guards.max_spread_to_sl_ratio:
            return GuardEvaluation(
                allowed=False,
                reason="SPREAD_TO_SL_RATIO_EXCEEDED",
                spread_pips=spread_pips,
            )

    return GuardEvaluation(allowed=True, reason="ok", spread_pips=spread_pips)
