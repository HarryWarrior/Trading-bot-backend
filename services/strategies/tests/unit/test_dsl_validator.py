"""Unit tests for Declarative DSL AST schema, validator, warmup formula, and hashing."""

from __future__ import annotations

import pytest

from strategies_service.domain.dsl import (
    StrategyAstValidator,
    compute_definition_sha256,
    parse_strategy_definition,
)
from strategies_service.domain.errors import InvalidDslDefinition


def _base_definition(**overrides) -> dict:
    base = {
        "schema_version": 1,
        "base_timeframe": "M15",
        "supported_symbols": ["EURUSD", "GBPUSD"],
        "indicators": [
            {"id": "ema_fast", "type": "EMA", "params": {"period": 20, "source": "close"}},
            {"id": "ema_slow", "type": "EMA", "params": {"period": 50, "source": "close"}},
            {"id": "rsi_14", "type": "RSI", "params": {"period": 14, "source": "close"}},
            {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
        ],
        "rules": {
            "long_entry": {
                "op": "AND",
                "children": [
                    {
                        "op": "PRICE_RELATION",
                        "price_field": "close",
                        "price_offset": 0,
                        "comparator": "GT",
                        "target": {
                            "kind": "indicator",
                            "indicator_id": "ema_slow",
                            "output": "value",
                            "offset": 0,
                        },
                    },
                    {
                        "op": "CROSSES_ABOVE",
                        "left": {
                            "kind": "indicator",
                            "indicator_id": "rsi_14",
                            "output": "value",
                            "offset": 0,
                        },
                        "right": {"kind": "constant", "value": 45},
                    },
                ],
            },
            "short_entry": {
                "op": "CROSSES_BELOW",
                "left": {
                    "kind": "indicator",
                    "indicator_id": "rsi_14",
                    "output": "value",
                    "offset": 0,
                },
                "right": {"kind": "constant", "value": 55},
            },
            "long_exit": None,
            "short_exit": None,
        },
        "conflict_policy": "skip",
    }
    base.update(overrides)
    return base


def test_valid_definition_parses_computes_warmup_hash_and_summaries():
    validator = StrategyAstValidator()
    raw = _base_definition()
    res = validator.validate(
        raw,
        risk_config={"sl_mode": "atr_multiple", "sl_atr_mult": 1.5},
        execution_guards={"max_spread_to_sl_ratio": 0.15},
    )

    assert res.valid is True
    assert res.errors == []
    # ema_slow warmup = 100; rsi_14 crosses above = 15 + 1 = 16 -> max = 100
    assert res.warmup_bars == 100
    assert res.node_count == 4  # AND + PRICE_RELATION + CROSSES_ABOVE + CROSSES_BELOW
    assert res.ast_depth == 2
    assert res.definition_sha256 is not None and len(res.definition_sha256) == 64
    assert "close > ema_slow.value" in res.rule_summary_en
    assert "rsi_14.value" in res.rule_summary_es

    parsed = parse_strategy_definition(raw)
    assert parsed.base_timeframe == "M15"
    assert parsed.supported_symbols == ("EURUSD", "GBPUSD")


def test_canonical_sha256_is_stable_across_key_order_and_decimal_forms():
    d1 = _base_definition()
    d2 = _base_definition()
    d2["rules"]["long_entry"]["children"][1]["right"]["value"] = "45.00"
    h1 = compute_definition_sha256(
        d1,
        risk_config={"sl_mode": "atr_multiple", "sl_atr_mult": 1.5},
        execution_guards={"max_spread_to_sl_ratio": 0.15},
    )
    h2 = compute_definition_sha256(
        d2,
        risk_config={"sl_atr_mult": 1.5, "sl_mode": "atr_multiple"},
        execution_guards={"max_spread_to_sl_ratio": 0.15},
    )
    assert h1 == h2


def test_validator_rejects_unknown_indicator_op_output_and_missing_id_with_paths():
    validator = StrategyAstValidator()
    raw = _base_definition()
    raw["rules"]["long_entry"]["children"][1] = {
        "op": "GT",
        "left": {
            "kind": "indicator",
            "indicator_id": "missing_ind",
            "output": "value",
            "offset": 0,
        },
        "right": {"kind": "constant", "value": 10},
    }
    res = validator.validate(raw)
    assert res.valid is False
    paths = {e.path for e in res.errors}
    assert "rules.long_entry.children[1].left.indicator_id" in paths

    raw2 = _base_definition()
    raw2["rules"]["long_entry"]["children"][0]["target"]["output"] = "nonexistent_out"
    res2 = validator.validate(raw2)
    assert res2.valid is False
    assert any(e.path == "rules.long_entry.children[0].target.output" for e in res2.errors)

    raw3 = _base_definition()
    raw3["indicators"].append({"id": "bad_ind", "type": "ICHIMOKU", "params": {}})
    res3 = validator.validate(raw3)
    assert res3.valid is False
    assert any(e.path == "indicators[4].type" for e in res3.errors)

    raw4 = _base_definition()
    raw4["rules"]["short_entry"] = {"op": "EVAL_PYTHON", "code": "1+1"}
    res4 = validator.validate(raw4)
    assert res4.valid is False
    assert any(e.path == "rules.short_entry.op" for e in res4.errors)

    with pytest.raises(InvalidDslDefinition):
        validator.validate_or_raise(raw)


def test_validator_rejects_htf_and_session_box_invalid_configs():
    validator = StrategyAstValidator()

    # HTF <= base_timeframe
    raw_htf = _base_definition(
        base_timeframe="H1",
        indicators=[
            {"id": "htf_ema", "type": "HigherTimeframeEMA", "params": {"htf": "H1", "period": 50}},
        ],
        rules={
            "long_entry": {
                "op": "PRICE_RELATION",
                "price_field": "close",
                "price_offset": 0,
                "comparator": "GT",
                "target": {
                    "kind": "indicator",
                    "indicator_id": "htf_ema",
                    "output": "value",
                    "offset": 0,
                },
            },
            "short_entry": None,
        },
    )
    res_htf = validator.validate(raw_htf)
    assert res_htf.valid is False
    assert any("htf" in e.path for e in res_htf.errors)

    # SessionRangeBox with start == end
    raw_box_eq = _base_definition(
        base_timeframe="M15",
        indicators=[
            {
                "id": "box",
                "type": "SessionRangeBox",
                "params": {"session_start_utc": 7, "session_end_utc": 7},
            },
        ],
        rules={
            "long_entry": {
                "op": "GT",
                "left": {
                    "kind": "indicator",
                    "indicator_id": "box",
                    "output": "is_ready",
                    "offset": 0,
                },
                "right": {"kind": "constant", "value": 0},
            },
            "short_entry": None,
        },
    )
    res_eq = validator.validate(raw_box_eq)
    assert res_eq.valid is False

    # SessionRangeBox on D1
    raw_box_d1 = _base_definition(
        base_timeframe="D1",
        indicators=[
            {
                "id": "box",
                "type": "SessionRangeBox",
                "params": {"session_start_utc": 0, "session_end_utc": 7},
            },
        ],
        rules={
            "long_entry": {
                "op": "GT",
                "left": {
                    "kind": "indicator",
                    "indicator_id": "box",
                    "output": "is_ready",
                    "offset": 0,
                },
                "right": {"kind": "constant", "value": 0},
            },
            "short_entry": None,
        },
    )
    res_d1 = validator.validate(raw_box_d1)
    assert res_d1.valid is False


def test_validator_enforces_limits_offsets_constants_and_atr_adjustment():
    validator = StrategyAstValidator()

    # Negative offset & offset > 50
    raw_off = _base_definition()
    raw_off["rules"]["long_entry"]["children"][0]["price_offset"] = -1
    raw_off["rules"]["long_entry"]["children"][0]["target"]["offset"] = 51
    res_off = validator.validate(raw_off)
    assert not res_off.valid
    paths = {e.path for e in res_off.errors}
    assert "rules.long_entry.children[0].price_offset" in paths
    assert "rules.long_entry.children[0].target.offset" in paths

    # Depth > 6 (7 levels: NOT^6 -> GT)
    node = {
        "op": "GT",
        "left": {"kind": "indicator", "indicator_id": "rsi_14", "output": "value", "offset": 0},
        "right": {"kind": "constant", "value": 50},
    }
    for _ in range(6):
        node = {"op": "NOT", "child": node}
    raw_depth = _base_definition(rules={"long_entry": node, "short_entry": None})
    res_depth = validator.validate(raw_depth)
    assert not res_depth.valid
    assert any("depth" in e.code.lower() or "depth" in e.message.lower() for e in res_depth.errors)

    # Nodes > 64 (build 4 groups of 16 GTs = 4 + 64 + 1 = 69 nodes, depth 3)
    leaf = {
        "op": "GT",
        "left": {"kind": "indicator", "indicator_id": "rsi_14", "output": "value", "offset": 0},
        "right": {"kind": "constant", "value": 50},
    }
    raw_nodes = _base_definition(
        rules={
            "long_entry": {
                "op": "AND",
                "children": [{"op": "OR", "children": [leaf] * 16} for _ in range(4)],
            },
            "short_entry": None,
        }
    )
    res_nodes = validator.validate(raw_nodes)
    assert not res_nodes.valid
    assert any("node" in e.message.lower() for e in res_nodes.errors)

    # Too many indicators (> 12)
    raw_inds = _base_definition(
        indicators=[
            {"id": f"ema_{i}", "type": "EMA", "params": {"period": 5 + i, "source": "close"}}
            for i in range(13)
        ],
        rules={
            "long_entry": {
                "op": "GT",
                "left": {
                    "kind": "indicator",
                    "indicator_id": "ema_0",
                    "output": "value",
                    "offset": 0,
                },
                "right": {"kind": "constant", "value": 1},
            },
            "short_entry": None,
        },
    )
    res_inds = validator.validate(raw_inds)
    assert not res_inds.valid
    assert any(e.path == "indicators" for e in res_inds.errors)

    # Constant bounds & NaN/Inf
    raw_const = _base_definition()
    raw_const["rules"]["short_entry"] = {
        "op": "LT",
        "left": {"kind": "indicator", "indicator_id": "rsi_14", "output": "value", "offset": 0},
        "right": {"kind": "constant", "value": 2_000_000},
    }
    assert not validator.validate(raw_const).valid

    # atr_adjustment referencing non-ATR indicator or multiplier out of [-5, 5]
    raw_atr = _base_definition()
    raw_atr["rules"]["long_entry"]["children"][0]["target"]["atr_adjustment"] = {
        "atr_indicator_id": "rsi_14",
        "multiplier": 6.0,
    }
    res_atr = validator.validate(raw_atr)
    assert not res_atr.valid

    # Both entries null
    raw_no_entry = _base_definition(rules={"long_entry": None, "short_entry": None})
    assert not validator.validate(raw_no_entry).valid


def test_warmup_bars_formulas_and_warnings():
    validator = StrategyAstValidator()

    # HigherTimeframeEMA(H4, 50) on M15 -> 50 * 2 * (240 / 15) = 1600
    raw_mtf = _base_definition(
        base_timeframe="M15",
        indicators=[
            {"id": "htf_50", "type": "HigherTimeframeEMA", "params": {"htf": "H4", "period": 50}},
            {
                "id": "macd",
                "type": "MACD",
                "params": {"fast_period": 12, "slow_period": 26, "signal_period": 9},
            },
            {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
        ],
        rules={
            "long_entry": {
                "op": "AND",
                "children": [
                    {
                        "op": "PRICE_RELATION",
                        "price_field": "close",
                        "price_offset": 0,
                        "comparator": "GT",
                        "target": {
                            "kind": "indicator",
                            "indicator_id": "htf_50",
                            "output": "value",
                            "offset": 0,
                            "atr_adjustment": {"atr_indicator_id": "atr_14", "multiplier": 0.5},
                        },
                    },
                    {
                        "op": "CROSSES_ABOVE",
                        "left": {
                            "kind": "indicator",
                            "indicator_id": "macd",
                            "output": "line",
                            "offset": 0,
                        },
                        "right": {
                            "kind": "indicator",
                            "indicator_id": "macd",
                            "output": "signal",
                            "offset": 0,
                        },
                    },
                ],
            },
            "short_entry": None,
        },
    )
    res_mtf = validator.validate(
        raw_mtf,
        execution_guards={"max_spread_to_sl_ratio": 0.20},
    )
    assert res_mtf.valid is True
    assert res_mtf.warmup_bars == 1600
    assert any("0.15" in w for w in res_mtf.warnings)
    assert any("short_entry" in w for w in res_mtf.warnings)
    assert any("warmup_bars" in w for w in res_mtf.warnings)

    # CROSSES_ABOVE adds +1 to both operands (even when right is larger warmup)
    raw_cross = _base_definition(
        indicators=[
            {"id": "sma_5", "type": "SMA", "params": {"period": 5}},
            {"id": "sma_10", "type": "SMA", "params": {"period": 10}},
        ],
        rules={
            "long_entry": {
                "op": "CROSSES_ABOVE",
                "left": {
                    "kind": "indicator",
                    "indicator_id": "sma_5",
                    "output": "value",
                    "offset": 0,
                },
                "right": {
                    "kind": "indicator",
                    "indicator_id": "sma_10",
                    "output": "value",
                    "offset": 0,
                },
            },
            "short_entry": None,
        },
    )
    res_cross = validator.validate(raw_cross)
    assert res_cross.valid is True
    assert res_cross.warmup_bars == 11

    # SessionRangeBox on M15 -> 192
    raw_box = _base_definition(
        base_timeframe="M15",
        indicators=[
            {
                "id": "box",
                "type": "SessionRangeBox",
                "params": {"session_start_utc": 0, "session_end_utc": 7},
            },
        ],
        rules={
            "long_entry": {
                "op": "GT",
                "left": {
                    "kind": "indicator",
                    "indicator_id": "box",
                    "output": "is_ready",
                    "offset": 0,
                },
                "right": {"kind": "constant", "value": 0},
            },
            "short_entry": None,
        },
    )
    assert validator.validate(raw_box).warmup_bars == 192


def test_validator_v2_indicators_warmup_and_session_vwap_d1_rejection():
    validator = StrategyAstValidator()

    raw_v2 = _base_definition(
        base_timeframe="M15",
        indicators=[
            {
                "id": "swing",
                "type": "SwingPivotStructure",
                "params": {"left_bars": 6, "right_lag": 4},
            },
            {
                "id": "fvg",
                "type": "FairValueGap",
                "params": {"min_body_atr": 0.75, "max_age_bars": 30, "atr_period": 14},
            },
            {
                "id": "vwap",
                "type": "SessionVWAP",
                "params": {"session_start_utc": 0},
            },
            {
                "id": "vol",
                "type": "AtrPercentileRegime",
                "params": {"atr_period": 14, "rank_window": 100},
            },
        ],
        rules={
            "long_entry": {
                "op": "AND",
                "children": [
                    {
                        "op": "GT",
                        "left": {
                            "kind": "indicator",
                            "indicator_id": "swing",
                            "output": "bos_confirmed",
                            "offset": 0,
                        },
                        "right": {"kind": "constant", "value": 0},
                    },
                    {
                        "op": "GT",
                        "left": {
                            "kind": "indicator",
                            "indicator_id": "fvg",
                            "output": "bull_active",
                            "offset": 0,
                        },
                        "right": {"kind": "constant", "value": 0},
                    },
                    {
                        "op": "PRICE_RELATION",
                        "price_field": "close",
                        "price_offset": 0,
                        "comparator": "GT",
                        "target": {
                            "kind": "indicator",
                            "indicator_id": "vwap",
                            "output": "vwap",
                            "offset": 0,
                        },
                    },
                    {
                        "op": "BETWEEN",
                        "target": {
                            "kind": "indicator",
                            "indicator_id": "vol",
                            "output": "percentile",
                            "offset": 0,
                        },
                        "min": {"kind": "constant", "value": 20},
                        "max": {"kind": "constant", "value": 80},
                    },
                ],
            },
            "short_entry": None,
        },
    )
    res = validator.validate(raw_v2)
    assert res.valid is True, res.errors
    # max(swing=11, fvg=15, vwap=96, vol=114) = 114
    assert res.warmup_bars == 114

    # SessionVWAP rejected on D1 base_timeframe
    raw_d1 = _base_definition(
        base_timeframe="D1",
        indicators=[{"id": "vwap", "type": "SessionVWAP", "params": {"session_start_utc": 0}}],
        rules={
            "long_entry": {
                "op": "PRICE_RELATION",
                "price_field": "close",
                "price_offset": 0,
                "comparator": "GT",
                "target": {
                    "kind": "indicator",
                    "indicator_id": "vwap",
                    "output": "vwap",
                    "offset": 0,
                },
            },
            "short_entry": None,
        },
    )
    res_d1 = validator.validate(raw_d1)
    assert res_d1.valid is False
    assert any(e.code == "INVALID_TIMEFRAME_FOR_SESSION_VWAP" for e in res_d1.errors)
