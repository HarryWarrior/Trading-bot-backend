"""Unit tests for CausalMarketView anti-lookahead and curated strategy templates."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from strategies_service.domain.catalog import (
    STRATEGY_CATALOG,
    evaluate_template,
    validate_template_params,
)
from strategies_service.domain.errors import InvalidStrategyParams, UnknownTemplate
from strategies_service.domain.models import (
    Bar,
    CausalMarketView,
    OpenPositionView,
    OrderAction,
    Side,
)


def _bars(closes: list[str], spread_points: int = 12) -> list[Bar]:
    t0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    out: list[Bar] = []
    for i, c in enumerate(closes):
        price = Decimal(c)
        out.append(
            Bar(
                time=t0 + timedelta(minutes=15 * i),
                open=price,
                high=price + Decimal("0.00050"),
                low=price - Decimal("0.00050"),
                close=price,
                volume=100,
                spread_points=spread_points,
            )
        )
    return out


def test_causal_market_view_forbids_lookahead():
    bars = _bars(["1.10000", "1.10100", "1.10200", "1.99999"])
    view = CausalMarketView(bars, end_idx=2)

    assert len(view) == 3
    assert view.current.close == Decimal("1.10200")
    assert [b.close for b in view.bars()] == [
        Decimal("1.10000"),
        Decimal("1.10100"),
        Decimal("1.10200"),
    ]
    assert view.closes(2) == [Decimal("1.10100"), Decimal("1.10200")]
    with pytest.raises(IndexError):
        _ = view.at(3)


def test_catalog_contains_curated_templates_and_validates_params():
    keys = {tpl.key for tpl in STRATEGY_CATALOG}
    assert {"ema_atr_trend", "rsi_mean_reversion"} <= keys

    clean = validate_template_params("ema_atr_trend", {"fast_period": 10, "slow_period": 30})
    assert clean["fast_period"] == 10
    assert clean["slow_period"] == 30
    assert clean["volume_lots"] == 0.1

    with pytest.raises(UnknownTemplate):
        validate_template_params("nonexistent", {})

    with pytest.raises(InvalidStrategyParams):
        validate_template_params("ema_atr_trend", {"fast_period": 50, "slow_period": 20})

    with pytest.raises(InvalidStrategyParams):
        validate_template_params("ema_atr_trend", {"unknown_param": 123})


def test_ema_atr_trend_emits_hedging_close_before_opposite_open():
    # Downtrend followed by sharp rally triggers bullish EMA crossover on the last bar.
    closes = ["1.10500"] * 10 + ["1.10100", "1.09900", "1.10300", "1.10900"]
    bars = _bars(closes)
    params = validate_template_params(
        "ema_atr_trend",
        {"fast_period": 3, "slow_period": 6, "atr_period": 4, "volume_lots": 0.25},
    )
    view = CausalMarketView(bars, end_idx=len(bars) - 1)
    short_pos = OpenPositionView(
        ticket=777123,
        symbol="EURUSD",
        side=Side.SELL,
        volume_lots=Decimal("0.25"),
        open_price=Decimal("1.10300"),
    )

    intents = evaluate_template("ema_atr_trend", params, "EURUSD", view, [short_pos])

    assert len(intents) == 2
    assert intents[0].action == OrderAction.CLOSE_POSITION
    assert intents[0].position_ticket == 777123
    assert intents[0].reduce_only is True
    assert intents[1].action == OrderAction.OPEN_MARKET
    assert intents[1].side == Side.BUY
    assert intents[1].volume_lots == Decimal("0.25")
    assert intents[1].sl is not None and intents[1].sl < bars[-1].close
    assert intents[1].tp is not None and intents[1].tp > bars[-1].close


def test_rsi_mean_reversion_triggers_on_oversold_recovery():
    # Steep drop pushes RSI below 30, then rebound crosses back above 30.
    closes = [
        "1.12000",
        "1.11800",
        "1.11600",
        "1.11400",
        "1.11200",
        "1.11000",
        "1.10800",
        "1.10600",
        "1.11100",
    ]
    bars = _bars(closes)
    params = validate_template_params(
        "rsi_mean_reversion",
        {
            "rsi_period": 5,
            "oversold": 30.0,
            "overbought": 70.0,
            "atr_period": 4,
            "volume_lots": 0.10,
        },
    )
    view = CausalMarketView(bars, end_idx=len(bars) - 1)

    intents = evaluate_template("rsi_mean_reversion", params, "EURUSD", view, [])

    assert len(intents) == 1
    assert intents[0].action == OrderAction.OPEN_MARKET
    assert intents[0].side == Side.BUY
    assert intents[0].volume_lots == Decimal("0.10")
