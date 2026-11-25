"""Fail-closed risk guard and 3-step quantity normalizer (Vibe-Trading + ValueCell patterns)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from execution_service.domain.errors import (
    AccountModeMismatch,
    ClosedMarketOrderMutationError,
    DailyLossLimitBreached,
    KillSwitchActive,
    MandateExpired,
    MandateRejected,
    MaxPositionsReached,
    StaleMarketData,
    SymbolNotAllowed,
)
from execution_service.domain.mandate import Mandate


@dataclass(frozen=True)
class ClampEvent:
    field: str
    requested: str
    clamped: str
    reason: str


@dataclass(frozen=True)
class MarketConstraint:
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: str
    volume_lots: Decimal
    reduce_only: bool = False


def normalize_and_clamp_order(
    *,
    requested_lots: Decimal,
    mandate_max_lots: Decimal,
    constraint: MarketConstraint,
) -> tuple[Decimal, list[ClampEvent]]:
    """3-step pipeline: mandate clamp -> symbol lot step quantization -> min lot check."""
    clamps: list[ClampEvent] = []
    qty = requested_lots

    cap = min(mandate_max_lots, constraint.volume_max)
    if qty > cap:
        clamps.append(
            ClampEvent(
                field="volume_lots",
                requested=str(qty),
                clamped=str(cap),
                reason="Clamped to mandate/symbol max volume",
            )
        )
        qty = cap

    step = constraint.volume_step
    steps = (qty / step).to_integral_value(rounding=ROUND_DOWN)
    quantized = steps * step
    if quantized != qty:
        clamps.append(
            ClampEvent(
                field="volume_lots",
                requested=str(qty),
                clamped=str(quantized),
                reason=f"Quantized to symbol lot step {step}",
            )
        )
        qty = quantized

    if qty < constraint.volume_min:
        raise MandateRejected(
            f"Normalized volume {qty} falls below symbol minimum {constraint.volume_min}"
        )
    return qty, clamps


def evaluate_order_guard(
    *,
    order: OrderRequest,
    mandate: Mandate | None,
    constraint: MarketConstraint,
    now: datetime,
    daily_realized_loss_usd: Decimal,
    open_positions_count: int,
    actual_trade_mode: str | None,
    market_open: bool,
    data_quality_stale: bool,
    kill_switch_active: bool,
) -> tuple[Decimal, list[ClampEvent]]:
    """Verify kill switch, market open, staleness, mandate limits, and clamp lots."""
    if not order.reduce_only and kill_switch_active:
        raise KillSwitchActive()

    if order.reduce_only:
        step = constraint.volume_step
        steps = (order.volume_lots / step).to_integral_value(rounding=ROUND_DOWN)
        return max(constraint.volume_min, steps * step), []

    if not market_open:
        raise ClosedMarketOrderMutationError()
    if data_quality_stale:
        raise StaleMarketData("Market quote feed is stale; refusing risk-increasing entry")

    if mandate is None or not mandate.is_active(now):
        raise MandateExpired("No active un-expired Mandate for live entry")
    sym = order.symbol.strip().upper()
    if sym not in mandate.allowed_symbols:
        raise SymbolNotAllowed(f"Symbol {sym} is not in mandate allowed_symbols")
    if daily_realized_loss_usd >= mandate.max_daily_loss_usd:
        raise DailyLossLimitBreached(
            f"Daily realized loss {daily_realized_loss_usd} reached limit {mandate.max_daily_loss_usd}"
        )
    if open_positions_count >= mandate.max_open_positions:
        raise MaxPositionsReached(
            f"Open positions {open_positions_count} reached cap {mandate.max_open_positions}"
        )
    if actual_trade_mode is not None and actual_trade_mode != mandate.expected_trade_mode:
        raise AccountModeMismatch(
            f"Expected broker trade_mode {mandate.expected_trade_mode}, got {actual_trade_mode}"
        )

    return normalize_and_clamp_order(
        requested_lots=order.volume_lots,
        mandate_max_lots=mandate.max_position_lots,
        constraint=constraint,
    )
