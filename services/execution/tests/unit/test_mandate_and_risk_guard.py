"""Unit tests for frozen Mandate, 3-step clamping, reduce_only exemption, closed market, and stale feeds."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from execution_service.domain.circuit_breaker import CircuitBreaker, assess_data_quality
from execution_service.domain.errors import (
    AccountModeMismatch,
    ClosedMarketOrderMutationError,
    DailyLossLimitBreached,
    KillSwitchActive,
    MandateExpired,
    MaxPositionsReached,
    StaleMarketData,
    SymbolNotAllowed,
)
from execution_service.domain.mandate import Mandate, build_consent_token_sha256
from execution_service.domain.risk_guard import (
    MarketConstraint,
    OrderRequest,
    evaluate_order_guard,
)

T0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


def _mandate(**overrides) -> Mandate:
    base = dict(
        id="m1",
        user_id="u1",
        deployment_id="dep-1",
        account_ref="123@Demo",
        expected_trade_mode="demo",
        max_daily_loss_usd=Decimal("200.00"),
        max_position_lots=Decimal("0.20"),
        max_open_positions=2,
        allowed_symbols=("EURUSD", "XAUUSD"),
        expires_at=T0 + timedelta(days=7),
        consent_token_sha256=build_consent_token_sha256("promote-live"),
        issued_at=T0,
    )
    base.update(overrides)
    return Mandate(**base)


def test_mandate_is_frozen_and_hashes_consent():
    m = _mandate()
    assert len(m.consent_token_sha256) == 64
    with pytest.raises(FrozenInstanceError):
        m.max_position_lots = Decimal("5.00")  # type: ignore[misc]


def test_three_step_normalizer_clamps_to_mandate_and_step():
    m = _mandate(max_position_lots=Decimal("0.25"))
    constraint = MarketConstraint(
        volume_min=Decimal("0.01"), volume_step=Decimal("0.02"), volume_max=Decimal("10.00")
    )
    req = OrderRequest(
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.75"),
        reduce_only=False,
    )
    qty, clamps = evaluate_order_guard(
        order=req,
        mandate=m,
        constraint=constraint,
        now=T0 + timedelta(minutes=5),
        daily_realized_loss_usd=Decimal("0"),
        open_positions_count=0,
        actual_trade_mode="demo",
        market_open=True,
        data_quality_stale=False,
        kill_switch_active=False,
    )
    # 0.75 -> clamped to mandate max 0.25 -> quantized to step 0.02 = 0.24
    assert qty == Decimal("0.24")
    assert len(clamps) == 2


def test_reduce_only_bypasses_expired_mandate_daily_loss_and_halt():
    m = _mandate(expires_at=T0 - timedelta(minutes=1))
    constraint = MarketConstraint(
        volume_min=Decimal("0.01"), volume_step=Decimal("0.01"), volume_max=Decimal("10.00")
    )
    qty, _ = evaluate_order_guard(
        order=OrderRequest(
            symbol="EURUSD", side="SELL", volume_lots=Decimal("0.10"), reduce_only=True
        ),
        mandate=m,
        constraint=constraint,
        now=T0,
        daily_realized_loss_usd=Decimal("999.00"),
        open_positions_count=5,
        actual_trade_mode="demo",
        market_open=True,
        data_quality_stale=True,
        kill_switch_active=True,
    )
    assert qty == Decimal("0.10")


def test_risk_guard_rejects_violations_fail_closed():
    m = _mandate()
    constraint = MarketConstraint(Decimal("0.01"), Decimal("0.01"), Decimal("10.00"))
    common = dict(
        order=OrderRequest(
            symbol="EURUSD", side="BUY", volume_lots=Decimal("0.10"), reduce_only=False
        ),
        mandate=m,
        constraint=constraint,
        now=T0,
        daily_realized_loss_usd=Decimal("0"),
        open_positions_count=0,
        actual_trade_mode="demo",
        market_open=True,
        data_quality_stale=False,
        kill_switch_active=False,
    )

    with pytest.raises(KillSwitchActive):
        evaluate_order_guard(**{**common, "kill_switch_active": True})
    with pytest.raises(ClosedMarketOrderMutationError):
        evaluate_order_guard(**{**common, "market_open": False})
    with pytest.raises(StaleMarketData):
        evaluate_order_guard(**{**common, "data_quality_stale": True})
    with pytest.raises(MandateExpired):
        evaluate_order_guard(**{**common, "now": T0 + timedelta(days=8)})
    with pytest.raises(SymbolNotAllowed):
        evaluate_order_guard(
            **{
                **common,
                "order": OrderRequest(symbol="USDJPY", side="BUY", volume_lots=Decimal("0.10")),
            }
        )
    with pytest.raises(DailyLossLimitBreached):
        evaluate_order_guard(**{**common, "daily_realized_loss_usd": Decimal("200.00")})
    with pytest.raises(MaxPositionsReached):
        evaluate_order_guard(**{**common, "open_positions_count": 2})
    with pytest.raises(AccountModeMismatch):
        evaluate_order_guard(**{**common, "actual_trade_mode": "real"})


def test_data_quality_and_circuit_breaker():
    dq_ok = assess_data_quality(T0 - timedelta(seconds=30), T0, max_stale_seconds=120)
    dq_stale = assess_data_quality(T0 - timedelta(seconds=121), T0, max_stale_seconds=120)
    assert dq_ok.is_stale is False
    assert dq_stale.is_stale is True

    cb = CircuitBreaker(threshold=2)
    cb1 = cb.record_failure(T0, cooldown_seconds=30)
    assert cb1.is_open(T0) is False
    cb2 = cb1.record_failure(T0, cooldown_seconds=30)
    assert cb2.is_open(T0) is True
    assert cb2.is_open(T0 + timedelta(seconds=31)) is False
