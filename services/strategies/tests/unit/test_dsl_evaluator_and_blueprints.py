"""Unit tests for CausalDslEvaluator, same-bar exit-before-entry precedence, and 5 blueprints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from strategies_service.domain.blueprints import (
    BUILDER_INDICATOR_CATALOG,
    BUILDER_OPERATOR_CATALOG,
    STARTER_BLUEPRINTS,
    get_blueprint,
)
from strategies_service.domain.dsl import StrategyAstValidator, parse_strategy_definition
from strategies_service.domain.dsl_evaluator import CausalDslEvaluator
from strategies_service.domain.models import (
    Bar,
    CausalMarketView,
    OpenPositionView,
    OrderAction,
    Side,
)


def _mk_bars(closes: list[str], *, step_minutes: int = 15, start_hour: int = 8) -> list[Bar]:
    t0 = datetime(2026, 3, 2, start_hour, 0, tzinfo=UTC)
    out: list[Bar] = []
    for i, c in enumerate(closes):
        px = Decimal(c)
        out.append(
            Bar(
                time=t0 + timedelta(minutes=step_minutes * i),
                open=px,
                high=px + Decimal("0.00050"),
                low=px - Decimal("0.00050"),
                close=px,
                volume=100,
            )
        )
    return out


def test_all_7_starter_blueprints_validate_and_catalog_complete():
    assert len(STARTER_BLUEPRINTS) == 7
    keys = [b.key for b in STARTER_BLUEPRINTS]
    assert keys == [
        "ema_pullback_rsi",
        "donchian_atr_breakout",
        "bb_adx_mean_reversion",
        "mtf_ema_bias_entry",
        "session_sweep_reversal",
        "smc_bos_fvg_pullback",
        "vwap_adx_exhaustion_reversion",
    ]
    assert len(BUILDER_INDICATOR_CATALOG) == 14
    assert len(BUILDER_OPERATOR_CATALOG) == 10
    assert all(item.help_topic_id for item in BUILDER_INDICATOR_CATALOG)
    assert all(item.help_topic_id for item in BUILDER_OPERATOR_CATALOG)

    validator = StrategyAstValidator()
    for bp in STARTER_BLUEPRINTS:
        res = validator.validate(
            bp.definition,
            risk_config=bp.risk_config,
            execution_guards=bp.execution_guards,
        )
        assert res.valid is True, f"Blueprint {bp.key} failed validation: {res.errors}"
        assert res.warmup_bars >= 1
        assert res.definition_sha256 is not None

    assert get_blueprint("ema_pullback_rsi").recommended_timeframe == "M15"
    assert get_blueprint("smc_bos_fvg_pullback").recommended_timeframe == "M15"
    assert get_blueprint("vwap_adx_exhaustion_reversion").recommended_timeframe == "M15"


def test_evaluator_warmup_gate_and_truncation_parity():
    defn = parse_strategy_definition(
        {
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD"],
            "indicators": [
                {"id": "sma_3", "type": "SMA", "params": {"period": 3, "source": "close"}},
                {"id": "atr_3", "type": "ATR", "params": {"period": 3}},
            ],
            "rules": {
                "long_entry": {
                    "op": "PRICE_RELATION",
                    "price_field": "close",
                    "price_offset": 0,
                    "comparator": "GT",
                    "target": {
                        "kind": "indicator",
                        "indicator_id": "sma_3",
                        "output": "value",
                        "offset": 0,
                        "atr_adjustment": {"atr_indicator_id": "atr_3", "multiplier": "0.1"},
                    },
                },
                "short_entry": None,
            },
            "conflict_policy": "skip",
        }
    )
    # warmup_bars = max(4, 3) = 4 (atr_3 warmup = 3+1 = 4)
    bars = _mk_bars(["1.10000", "1.10000", "1.10000", "1.10500", "1.10600"])
    evaluator = CausalDslEvaluator()
    full = evaluator.evaluate_series(
        defn, bars, risk_config={"sl_mode": "atr_multiple", "sl_atr_mult": 1.5}
    )
    assert full.warmup_bars == 4
    # Bars 0, 1, 2 (< warmup 4) must not fire
    assert all(s.desired_side is None for s in full.signals[:3])
    # Bar 3 (len(visible) == 4 == warmup_bars) fires BUY
    assert full.signals[3].desired_side == Side.BUY
    assert "atr" in full.signals[3].context

    # Truncation parity
    for k in range(len(bars)):
        prefix = evaluator.signals_for_series(
            defn, bars[: k + 1], risk_config={"sl_mode": "atr_multiple", "sl_atr_mult": 1.5}
        )
        assert prefix == full.signals[: k + 1]


def test_same_bar_exit_before_entry_and_conflict_skip_and_hedging_close():
    defn = parse_strategy_definition(
        {
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD"],
            "indicators": [
                {"id": "sma_2", "type": "SMA", "params": {"period": 2, "source": "close"}},
            ],
            "rules": {
                # Both long_entry and long_exit fire whenever close > 1.1020
                "long_entry": {
                    "op": "GT",
                    "left": {"kind": "price", "field": "close", "offset": 0},
                    "right": {"kind": "constant", "value": "1.1020"},
                },
                "long_exit": {
                    "op": "GT",
                    "left": {"kind": "price", "field": "close", "offset": 0},
                    "right": {"kind": "constant", "value": "1.1020"},
                },
                # short_entry triggers when close > 1.1040 AND < 1.1080
                "short_entry": {
                    "op": "BETWEEN",
                    "target": {"kind": "price", "field": "close", "offset": 0},
                    "min": {"kind": "constant", "value": "1.1040"},
                    "max": {"kind": "constant", "value": "1.1080"},
                },
            },
            "conflict_policy": "skip",
        }
    )
    bars = _mk_bars(["1.10000", "1.10100", "1.10300"])
    evaluator = CausalDslEvaluator()
    res = evaluator.evaluate_series(defn, bars)
    sig = res.signals[-1]
    # long_exit and long_entry both fired -> exit_long=True AND new long_entry suppressed!
    assert sig.exit_long is True
    assert sig.context["exit_long"] == "true"
    assert sig.desired_side is None

    # on_bar emits hedging CLOSE_POSITION by ticket for open BUY
    open_buy = OpenPositionView(
        ticket=9001,
        symbol="EURUSD",
        side=Side.BUY,
        volume_lots=Decimal("0.10"),
        open_price=Decimal("1.10000"),
    )
    intents = evaluator.on_bar(defn, "EURUSD", CausalMarketView(bars, 2), [open_buy])
    assert len(intents) == 1
    assert intents[0].action == OrderAction.CLOSE_POSITION
    assert intents[0].position_ticket == 9001
    assert intents[0].reduce_only is True

    # Conflict policy skip: both long_entry and short_entry true when long_exit is false
    defn_conflict = parse_strategy_definition(
        {
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD"],
            "indicators": [
                {"id": "sma_2", "type": "SMA", "params": {"period": 2, "source": "close"}},
            ],
            "rules": {
                "long_entry": {
                    "op": "GT",
                    "left": {"kind": "price", "field": "close", "offset": 0},
                    "right": {"kind": "constant", "value": "1.1020"},
                },
                "short_entry": {
                    "op": "BETWEEN",
                    "target": {"kind": "price", "field": "close", "offset": 0},
                    "min": {"kind": "constant", "value": "1.1010"},
                    "max": {"kind": "constant", "value": "1.1080"},
                },
            },
            "conflict_policy": "skip",
        }
    )
    conflict_res = evaluator.evaluate_series(defn_conflict, bars)
    assert conflict_res.conflicting_signal_count == 1
    assert conflict_res.signals[-1].desired_side is None
    assert conflict_res.signals[-1].reason == "conflicting_entry_skipped"
