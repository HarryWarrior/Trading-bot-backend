"""Unit tests for Break-Even, ATR/R-multiple trailing, monotonic SL, and stops_level clamp."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from execution_service.domain.models import BarData, QuoteData
from execution_service.domain.position_manager import (
    PositionManagementState,
    evaluate_position_management,
)
from execution_service.domain.sizing import RiskConfig


def _quote(
    *,
    bid: str,
    ask: str,
    point: str = "0.00001",
    tick_size: str = "0.00001",
    stops_level: int = 10,
    freeze_level: int = 0,
) -> QuoteData:
    return QuoteData(
        symbol="EURUSD",
        bid=Decimal(bid),
        ask=Decimal(ask),
        point=Decimal(point),
        volume_min=Decimal("0.01"),
        volume_step=Decimal("0.01"),
        volume_max=Decimal("100.00"),
        tick_time=datetime(2026, 6, 1, 13, 0, tzinfo=UTC),
        tick_size=Decimal(tick_size),
        stops_level=stops_level,
        freeze_level=freeze_level,
    )


def test_break_even_triggers_once_and_never_widens():
    now = datetime(2026, 6, 1, 13, 0, tzinfo=UTC)
    state = PositionManagementState(
        deployment_id="dep-1",
        position_ticket=101,
        symbol="EURUSD",
        side="BUY",
        entry_price=Decimal("1.10000"),
        initial_sl=Decimal("1.09800"),  # R = 0.00200 (20 pips)
        initial_risk_dist=Decimal("0.00200"),
        current_sl=Decimal("1.09800"),
        current_tp=Decimal("1.10600"),
    )
    rc = RiskConfig(be_trigger_r=Decimal("1.5"), be_offset_pips=Decimal("2"), trail_mode="none")

    # +1.0R (1.10200) -> does NOT trigger BE
    dec1 = evaluate_position_management(
        state=state,
        risk_config=rc,
        latest_bar=None,
        atr_curr=Decimal("0.00150"),
        quote=_quote(bid="1.10200", ask="1.10212"),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec1.should_modify is False
    assert dec1.updated_state.be_triggered is False

    # +1.5R (1.10300) -> triggers BE at entry + 2 pips = 1.10020
    dec2 = evaluate_position_management(
        state=state,
        risk_config=rc,
        latest_bar=None,
        atr_curr=Decimal("0.00150"),
        quote=_quote(bid="1.10300", ask="1.10312"),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec2.should_modify is True
    assert dec2.new_sl == Decimal("1.10020")
    assert dec2.updated_state.be_triggered is True
    assert dec2.updated_state.be_triggered_at == now

    # Price pulls back slightly to 1.10100 -> BE already triggered, SL must NOT widen
    dec3 = evaluate_position_management(
        state=dec2.updated_state,
        risk_config=rc,
        latest_bar=None,
        atr_curr=Decimal("0.00150"),
        quote=_quote(bid="1.10100", ask="1.10112"),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec3.should_modify is False
    assert dec3.updated_state.current_sl == Decimal("1.10020")


def test_atr_trailing_sell_monotonic_and_stops_level_clamp():
    now = datetime(2026, 6, 1, 14, 0, tzinfo=UTC)
    state = PositionManagementState(
        deployment_id="dep-2",
        position_ticket=202,
        symbol="EURUSD",
        side="SELL",
        entry_price=Decimal("1.10000"),
        initial_sl=Decimal("1.10300"),
        initial_risk_dist=Decimal("0.00300"),
        current_sl=Decimal("1.10300"),
        current_tp=Decimal("1.09400"),
    )
    rc = RiskConfig(trail_mode="atr", trail_atr_mult=Decimal("1.5"))

    # ask = 1.09700, atr = 0.00100 -> candidate SL = 1.09700 + 0.00150 = 1.09850 < 1.10300
    dec = evaluate_position_management(
        state=state,
        risk_config=rc,
        latest_bar=BarData(
            time=now,
            open=Decimal("1.09900"),
            high=Decimal("1.09950"),
            low=Decimal("1.09680"),
            close=Decimal("1.09700"),
        ),
        atr_curr=Decimal("0.00100"),
        quote=_quote(bid="1.09688", ask="1.09700", stops_level=20),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec.should_modify is True
    assert dec.new_sl == Decimal("1.09850")

    # Tight ATR would put candidate inside stops_level (200 points? No, stops_level=200 * 0.00001 = 0.00200)
    # ask = 1.09700 -> min allowed SELL SL = 1.09900
    dec_clamped = evaluate_position_management(
        state=state,
        risk_config=RiskConfig(trail_mode="atr", trail_atr_mult=Decimal("0.5")),
        latest_bar=None,
        atr_curr=Decimal("0.00100"),
        quote=_quote(bid="1.09688", ask="1.09700", stops_level=200),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec_clamped.should_modify is True
    assert dec_clamped.new_sl == Decimal("1.09900")


def test_r_multiple_trailing_and_freeze_level_skip():
    now = datetime(2026, 6, 1, 15, 0, tzinfo=UTC)
    state = PositionManagementState(
        deployment_id="dep-3",
        position_ticket=303,
        symbol="EURUSD",
        side="BUY",
        entry_price=Decimal("1.10000"),
        initial_sl=Decimal("1.09800"),
        initial_risk_dist=Decimal("0.00200"),
        current_sl=Decimal("1.10100"),
        current_tp=Decimal("1.10800"),
    )
    rc = RiskConfig(trail_mode="r_multiple", trail_r_mult=Decimal("1.0"))

    # bid=1.10400, trail_dist=0.00200 -> candidate=1.10200 > 1.10100
    dec = evaluate_position_management(
        state=state,
        risk_config=rc,
        latest_bar=None,
        atr_curr=Decimal("0.00100"),
        quote=_quote(bid="1.10400", ask="1.10412", stops_level=10, freeze_level=0),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec.should_modify is True
    assert dec.new_sl == Decimal("1.10200")

    # Freeze level blocks modification when current_sl is within freeze distance of bid
    dec_frozen = evaluate_position_management(
        state=state,
        risk_config=rc,
        latest_bar=None,
        atr_curr=Decimal("0.00100"),
        quote=_quote(bid="1.10120", ask="1.10132", stops_level=10, freeze_level=50),
        pip_size=Decimal("0.0001"),
        now=now,
    )
    assert dec_frozen.should_modify is False
