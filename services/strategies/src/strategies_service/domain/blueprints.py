"""Phase 1 Starter Blueprints and Builder Catalog metadata (Spec 014 + Spec 011 topic IDs)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from strategies_service.domain.errors import UnknownBlueprint


@dataclass(frozen=True)
class BuilderIndicatorCatalogItem:
    type: str
    label: str
    help_topic_id: str
    params_schema: dict[str, Any]
    outputs: tuple[str, ...]
    warmup_formula_desc: str


@dataclass(frozen=True)
class BuilderOperatorCatalogItem:
    op: str
    label: str
    category: Literal["logical", "comparison", "temporal"]
    help_topic_id: str
    arity: str


@dataclass(frozen=True)
class StarterBlueprint:
    key: str
    name: str
    description: str
    market_regime: str
    recommended_symbols: tuple[str, ...]
    recommended_timeframe: str
    rationale: str
    definition: dict[str, Any]
    risk_config: dict[str, Any]
    execution_guards: dict[str, Any]


BUILDER_INDICATOR_CATALOG: tuple[BuilderIndicatorCatalogItem, ...] = (
    BuilderIndicatorCatalogItem(
        type="EMA",
        label="Exponential Moving Average (SMA-seeded)",
        help_topic_id="fast_period",
        params_schema={
            "period": {"type": "int", "min": 2, "max": 500, "default": 20},
            "source": {
                "type": "enum",
                "values": ["open", "high", "low", "close"],
                "default": "close",
            },
        },
        outputs=("value",),
        warmup_formula_desc="period * 2",
    ),
    BuilderIndicatorCatalogItem(
        type="SMA",
        label="Simple Moving Average",
        help_topic_id="slow_period",
        params_schema={
            "period": {"type": "int", "min": 2, "max": 500, "default": 20},
            "source": {
                "type": "enum",
                "values": ["open", "high", "low", "close"],
                "default": "close",
            },
        },
        outputs=("value",),
        warmup_formula_desc="period",
    ),
    BuilderIndicatorCatalogItem(
        type="RSI",
        label="Relative Strength Index (Wilder)",
        help_topic_id="rsi_period",
        params_schema={
            "period": {"type": "int", "min": 2, "max": 100, "default": 14},
            "source": {"type": "enum", "values": ["close", "hlc3"], "default": "close"},
        },
        outputs=("value",),
        warmup_formula_desc="period + 1",
    ),
    BuilderIndicatorCatalogItem(
        type="ATR",
        label="Average True Range (Wilder RMA)",
        help_topic_id="atr_period",
        params_schema={"period": {"type": "int", "min": 2, "max": 100, "default": 14}},
        outputs=("value",),
        warmup_formula_desc="period + 1",
    ),
    BuilderIndicatorCatalogItem(
        type="ADX",
        label="Average Directional Index (Wilder)",
        help_topic_id="custom_dsl_builder",
        params_schema={"period": {"type": "int", "min": 2, "max": 100, "default": 14}},
        outputs=("adx", "plus_di", "minus_di"),
        warmup_formula_desc="period * 2",
    ),
    BuilderIndicatorCatalogItem(
        type="BollingerBands",
        label="Bollinger Bands (Population StdDev)",
        help_topic_id="custom_dsl_builder",
        params_schema={
            "period": {"type": "int", "min": 5, "max": 200, "default": 20},
            "std_dev": {"type": "float", "min": 0.5, "max": 5.0, "default": 2.0},
            "source": {"type": "enum", "values": ["close"], "default": "close"},
        },
        outputs=("upper", "middle", "lower", "bandwidth"),
        warmup_formula_desc="period",
    ),
    BuilderIndicatorCatalogItem(
        type="DonchianChannel",
        label="Donchian Channel",
        help_topic_id="custom_dsl_builder",
        params_schema={"period": {"type": "int", "min": 2, "max": 200, "default": 20}},
        outputs=("high", "low", "middle"),
        warmup_formula_desc="period",
    ),
    BuilderIndicatorCatalogItem(
        type="MACD",
        label="MACD (SMA-seeded EMAs)",
        help_topic_id="custom_dsl_builder",
        params_schema={
            "fast_period": {"type": "int", "min": 2, "max": 100, "default": 12},
            "slow_period": {"type": "int", "min": 5, "max": 250, "default": 26},
            "signal_period": {"type": "int", "min": 2, "max": 50, "default": 9},
        },
        outputs=("line", "signal", "hist"),
        warmup_formula_desc="slow_period + signal_period",
    ),
    BuilderIndicatorCatalogItem(
        type="SessionRangeBox",
        label="Completed UTC Session Range Box",
        help_topic_id="session_range_box",
        params_schema={
            "session_start_utc": {"type": "int", "min": 0, "max": 23, "default": 0},
            "session_end_utc": {"type": "int", "min": 0, "max": 23, "default": 7},
        },
        outputs=("high", "low", "midpoint", "is_ready"),
        warmup_formula_desc="max(24, ceil(48h / tf_hours))",
    ),
    BuilderIndicatorCatalogItem(
        type="HigherTimeframeEMA",
        label="Higher-Timeframe EMA (Strictly Closed HTF Bars)",
        help_topic_id="higher_timeframe_ema",
        params_schema={
            "htf": {"type": "enum", "values": ["M15", "M30", "H1", "H4", "D1"], "default": "H4"},
            "period": {"type": "int", "min": 2, "max": 200, "default": 50},
            "source": {"type": "enum", "values": ["close"], "default": "close"},
        },
        outputs=("value",),
        warmup_formula_desc="period * 2 * (htf_minutes / base_tf_minutes)",
    ),
    BuilderIndicatorCatalogItem(
        type="SwingPivotStructure",
        label="Causal Swing Pivot Structure (BOS / CHoCH)",
        help_topic_id="swing_pivot_structure",
        params_schema={
            "left_bars": {"type": "int", "min": 3, "max": 20, "default": 5},
            "right_lag": {"type": "int", "min": 2, "max": 10, "default": 3},
        },
        outputs=(
            "last_swing_high",
            "last_swing_low",
            "trend_state",
            "bos_confirmed",
            "choch_confirmed",
        ),
        warmup_formula_desc="left_bars + right_lag + 1",
    ),
    BuilderIndicatorCatalogItem(
        type="FairValueGap",
        label="Causal 3-Bar Fair Value Gap (FVG)",
        help_topic_id="fair_value_gap",
        params_schema={
            "min_body_atr": {"type": "float", "min": 0.2, "max": 3.0, "default": 0.75},
            "max_age_bars": {"type": "int", "min": 5, "max": 100, "default": 30},
            "atr_period": {"type": "int", "min": 5, "max": 50, "default": 14},
        },
        outputs=(
            "bull_top",
            "bull_mid",
            "bull_bottom",
            "bull_active",
            "bear_top",
            "bear_mid",
            "bear_bottom",
            "bear_active",
        ),
        warmup_formula_desc="max(atr_period + 1, 3)",
    ),
    BuilderIndicatorCatalogItem(
        type="SessionVWAP",
        label="Intraday Session VWAP & 1-Sigma Bands",
        help_topic_id="session_vwap",
        params_schema={
            "session_start_utc": {"type": "int", "min": 0, "max": 23, "default": 0},
        },
        outputs=("vwap", "upper_1sd", "lower_1sd", "z_distance"),
        warmup_formula_desc="max(12, ceil(24h / tf_hours))",
    ),
    BuilderIndicatorCatalogItem(
        type="AtrPercentileRegime",
        label="ATR Volatility Percentile Regime (0..100)",
        help_topic_id="atr_percentile_regime",
        params_schema={
            "atr_period": {"type": "int", "min": 5, "max": 50, "default": 14},
            "rank_window": {"type": "int", "min": 20, "max": 500, "default": 100},
        },
        outputs=("percentile", "atr_ratio"),
        warmup_formula_desc="atr_period + rank_window",
    ),
)

BUILDER_OPERATOR_CATALOG: tuple[BuilderOperatorCatalogItem, ...] = (
    BuilderOperatorCatalogItem(
        op="AND",
        label="All Conditions Match (AND)",
        category="logical",
        help_topic_id="custom_dsl_builder",
        arity="1..16 children",
    ),
    BuilderOperatorCatalogItem(
        op="OR",
        label="Any Condition Matches (OR)",
        category="logical",
        help_topic_id="custom_dsl_builder",
        arity="1..16 children",
    ),
    BuilderOperatorCatalogItem(
        op="NOT",
        label="Negate Condition (NOT)",
        category="logical",
        help_topic_id="custom_dsl_builder",
        arity="1 child",
    ),
    BuilderOperatorCatalogItem(
        op="GT",
        label="Greater Than (>)",
        category="comparison",
        help_topic_id="price_relation",
        arity="2 operands",
    ),
    BuilderOperatorCatalogItem(
        op="LT",
        label="Less Than (<)",
        category="comparison",
        help_topic_id="price_relation",
        arity="2 operands",
    ),
    BuilderOperatorCatalogItem(
        op="CROSSES_ABOVE",
        label="Crosses Above",
        category="temporal",
        help_topic_id="crosses_above",
        arity="2 operands (series + target)",
    ),
    BuilderOperatorCatalogItem(
        op="CROSSES_BELOW",
        label="Crosses Below",
        category="temporal",
        help_topic_id="crosses_above",
        arity="2 operands (series + target)",
    ),
    BuilderOperatorCatalogItem(
        op="BETWEEN",
        label="Between (Inclusive)",
        category="comparison",
        help_topic_id="price_relation",
        arity="3 operands (target, min, max)",
    ),
    BuilderOperatorCatalogItem(
        op="IN_SESSION_UTC",
        label="In UTC Hour Session",
        category="temporal",
        help_topic_id="session_range_box",
        arity="start_hour_utc, end_hour_utc",
    ),
    BuilderOperatorCatalogItem(
        op="PRICE_RELATION",
        label="Price vs Target",
        category="comparison",
        help_topic_id="price_relation",
        arity="price_field[offset], comparator, target",
    ),
)


STARTER_BLUEPRINTS: tuple[StarterBlueprint, ...] = (
    StarterBlueprint(
        key="ema_pullback_rsi",
        name="EMA Trend Pullback + RSI Recovery",
        description="Trades macro EMA trend pullbacks confirmed by fast EMA reclaim and Wilder RSI recovery.",
        market_regime="trend",
        recommended_symbols=("EURUSD", "GBPUSD", "USDJPY"),
        recommended_timeframe="M15",
        rationale=(
            "High sample frequency across FX majors, enters after pullback exhaustion rather than chasing "
            "breakouts, and controls spread-to-SL ratio with 2.2R asymmetric payoff."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD", "GBPUSD", "USDJPY"],
            "indicators": [
                {"id": "ema_macro", "type": "EMA", "params": {"period": 200, "source": "close"}},
                {"id": "ema_fast", "type": "EMA", "params": {"period": 20, "source": "close"}},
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
                                "indicator_id": "ema_macro",
                                "output": "value",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "low",
                            "price_offset": 1,
                            "comparator": "LTE",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_fast",
                                "output": "value",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_fast",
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
                            "right": {"kind": "constant", "value": "45"},
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_macro",
                                "output": "value",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "high",
                            "price_offset": 1,
                            "comparator": "GTE",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_fast",
                                "output": "value",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_fast",
                                "output": "value",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "CROSSES_BELOW",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "55"},
                        },
                    ],
                },
                "long_exit": None,
                "short_exit": None,
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 2.2,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 1.0,
            "be_offset_pips": 0.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
        execution_guards={
            "session_start_utc": 7,
            "session_end_utc": 20,
            "max_spread_pips": 2.5,
            "max_spread_to_sl_ratio": 0.15,
        },
    ),
    StarterBlueprint(
        key="donchian_atr_breakout",
        name="Donchian Channel + ADX Volatility Breakout",
        description="Turtle-style Donchian channel breakout gated by ADX trend strength and directional DI alignment.",
        market_regime="breakout",
        recommended_symbols=("USDJPY", "XAUUSD", "GBPUSD"),
        recommended_timeframe="H1",
        rationale=(
            "Uses shifted dc_20[1] non-lookahead breakout levels, filters dead chop via ADX > 20, "
            "and uses ATR trailing stops to capture tail trends."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "H1",
            "supported_symbols": ["USDJPY", "XAUUSD", "GBPUSD"],
            "indicators": [
                {"id": "dc_20", "type": "DonchianChannel", "params": {"period": 20}},
                {"id": "adx_14", "type": "ADX", "params": {"period": 14}},
                {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
            ],
            "rules": {
                "long_entry": {
                    "op": "AND",
                    "children": [
                        {
                            "op": "GT",
                            "left": {"kind": "price", "field": "close", "offset": 0},
                            "right": {
                                "kind": "indicator",
                                "indicator_id": "dc_20",
                                "output": "high",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "20"},
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "plus_di",
                                "offset": 0,
                            },
                            "right": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "minus_di",
                                "offset": 0,
                            },
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {
                            "op": "LT",
                            "left": {"kind": "price", "field": "close", "offset": 0},
                            "right": {
                                "kind": "indicator",
                                "indicator_id": "dc_20",
                                "output": "low",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "20"},
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "minus_di",
                                "offset": 0,
                            },
                            "right": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "plus_di",
                                "offset": 0,
                            },
                        },
                    ],
                },
                "long_exit": None,
                "short_exit": None,
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 2.0,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 3.0,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 0.75,
            "risk_usd": None,
            "be_trigger_r": None,
            "be_offset_pips": 0.0,
            "trail_mode": "atr",
            "trail_atr_mult": 1.5,
            "trail_r_mult": None,
        },
        execution_guards={
            "session_start_utc": None,
            "session_end_utc": None,
            "max_spread_pips": None,
            "max_spread_to_sl_ratio": 0.15,
        },
    ),
    StarterBlueprint(
        key="bb_adx_mean_reversion",
        name="Bollinger Bands + Low-ADX Range Reversion",
        description="Mean reversion inside low-ADX ranging regimes with Bollinger band re-entry and middle-band exit.",
        market_regime="range",
        recommended_symbols=("EURUSD", "EURGBP", "AUDCAD"),
        recommended_timeframe="M15",
        rationale=(
            "Avoids fighting strong trends via strict ADX < 20 gating and closed-bar band re-entry "
            "confirmation, exiting cleanly on Bollinger middle-band reversion."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD", "EURGBP", "AUDCAD"],
            "indicators": [
                {
                    "id": "bb_20",
                    "type": "BollingerBands",
                    "params": {"period": 20, "std_dev": 2.0, "source": "close"},
                },
                {"id": "adx_14", "type": "ADX", "params": {"period": 14}},
                {"id": "rsi_14", "type": "RSI", "params": {"period": 14, "source": "close"}},
                {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
            ],
            "rules": {
                "long_entry": {
                    "op": "AND",
                    "children": [
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "20"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "low",
                            "price_offset": 1,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "bb_20",
                                "output": "lower",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "bb_20",
                                "output": "lower",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "35"},
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "20"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "high",
                            "price_offset": 1,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "bb_20",
                                "output": "upper",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "bb_20",
                                "output": "upper",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "65"},
                        },
                    ],
                },
                "long_exit": {
                    "op": "PRICE_RELATION",
                    "price_field": "close",
                    "price_offset": 0,
                    "comparator": "GT",
                    "target": {
                        "kind": "indicator",
                        "indicator_id": "bb_20",
                        "output": "middle",
                        "offset": 0,
                    },
                },
                "short_exit": {
                    "op": "PRICE_RELATION",
                    "price_field": "close",
                    "price_offset": 0,
                    "comparator": "LT",
                    "target": {
                        "kind": "indicator",
                        "indicator_id": "bb_20",
                        "output": "middle",
                        "offset": 0,
                    },
                },
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 1.6,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 0.9,
            "be_offset_pips": 0.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
        execution_guards={
            "session_start_utc": 7,
            "session_end_utc": 19,
            "max_spread_pips": 2.0,
            "max_spread_to_sl_ratio": 0.12,
        },
    ),
    StarterBlueprint(
        key="mtf_ema_bias_entry",
        name="Multi-Timeframe H4 Bias + M15 MACD/EMA Trigger",
        description="Aligns strictly closed H4 EMA macro trend bias with M15 EMA and MACD momentum triggers.",
        market_regime="mtf_trend",
        recommended_symbols=("EURUSD", "XAUUSD", "NAS100"),
        recommended_timeframe="M15",
        rationale=(
            "Demonstrates zero-lookahead multi-timeframe alignment (strictly completed H4 bars) "
            "paired with M15 MACD timing and 2.5R reward-to-risk."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD", "XAUUSD", "NAS100"],
            "indicators": [
                {
                    "id": "htf_ema_50",
                    "type": "HigherTimeframeEMA",
                    "params": {"htf": "H4", "period": 50, "source": "close"},
                },
                {"id": "ema_20", "type": "EMA", "params": {"period": 20, "source": "close"}},
                {
                    "id": "macd",
                    "type": "MACD",
                    "params": {"fast_period": 12, "slow_period": 26, "signal_period": 9},
                },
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
                                "indicator_id": "htf_ema_50",
                                "output": "value",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_20",
                                "output": "value",
                                "offset": 0,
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
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "macd",
                                "output": "line",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "htf_ema_50",
                                "output": "value",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "ema_20",
                                "output": "value",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "CROSSES_BELOW",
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
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "macd",
                                "output": "line",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                    ],
                },
                "long_exit": None,
                "short_exit": None,
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 2.5,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 1.0,
            "be_offset_pips": 0.0,
            "trail_mode": "r_multiple",
            "trail_atr_mult": None,
            "trail_r_mult": 1.0,
        },
        execution_guards={
            "session_start_utc": 7,
            "session_end_utc": 20,
            "max_spread_pips": 2.5,
            "max_spread_to_sl_ratio": 0.15,
        },
    ),
    StarterBlueprint(
        key="session_sweep_reversal",
        name="London/NY Liquidity Sweep Reversal",
        description="Fades false breakouts around the completed Asian range (00..07 UTC) upon box reclaim.",
        market_regime="session_reversal",
        recommended_symbols=("EURUSD", "GBPUSD", "XAUUSD"),
        recommended_timeframe="M15",
        rationale=(
            "Captures London-open stop-hunts around the completed Asian session range with exact "
            "reclaim confirmation, tight ATR invalidation SL, and 2.5R target."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD", "GBPUSD", "XAUUSD"],
            "indicators": [
                {
                    "id": "asian_box",
                    "type": "SessionRangeBox",
                    "params": {"session_start_utc": 0, "session_end_utc": 7},
                },
                {"id": "rsi_14", "type": "RSI", "params": {"period": 14, "source": "close"}},
                {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
            ],
            "rules": {
                "long_entry": {
                    "op": "AND",
                    "children": [
                        {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 16},
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "is_ready",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "low",
                            "price_offset": 1,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "low",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 1,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "low",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "low",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "45"},
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 16},
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "is_ready",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "high",
                            "price_offset": 1,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "high",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 1,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "high",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "asian_box",
                                "output": "high",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "55"},
                        },
                    ],
                },
                "long_exit": None,
                "short_exit": None,
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.25,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 2.5,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 1.0,
            "be_offset_pips": 0.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
        execution_guards={
            "session_start_utc": 7,
            "session_end_utc": 16,
            "max_spread_pips": 2.5,
            "max_spread_to_sl_ratio": 0.15,
        },
    ),
    StarterBlueprint(
        key="smc_bos_fvg_pullback",
        name="SMC Causal BOS + FVG Mitigation + Volatility Regime",
        description=(
            "Zero-lookahead market structure BOS/trend bias paired with an unmitigated 3-bar "
            "Fair Value Gap midpoint pullback and bounded ATR volatility regime."
        ),
        market_regime="trend",
        recommended_symbols=("EURUSD", "GBPUSD", "XAUUSD"),
        recommended_timeframe="M15",
        rationale=(
            "Avoids isolated Order Block failures (>55% standalone loss rate) by requiring causal "
            "swing structure alignment (lag-confirmed BOS), active FVG mitigation, and healthy volatility percentile."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD", "GBPUSD", "XAUUSD"],
            "indicators": [
                {
                    "id": "swing_struct",
                    "type": "SwingPivotStructure",
                    "params": {"left_bars": 5, "right_lag": 3},
                },
                {
                    "id": "fvg_zone",
                    "type": "FairValueGap",
                    "params": {"min_body_atr": 0.75, "max_age_bars": 30, "atr_period": 14},
                },
                {
                    "id": "vol_regime",
                    "type": "AtrPercentileRegime",
                    "params": {"atr_period": 14, "rank_window": 100},
                },
                {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
            ],
            "rules": {
                "long_entry": {
                    "op": "AND",
                    "children": [
                        {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 19},
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "swing_struct",
                                "output": "trend_state",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "fvg_zone",
                                "output": "bull_active",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "low",
                            "price_offset": 0,
                            "comparator": "LTE",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "fvg_zone",
                                "output": "bull_top",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "fvg_zone",
                                "output": "bull_mid",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "BETWEEN",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "vol_regime",
                                "output": "percentile",
                                "offset": 0,
                            },
                            "min": {"kind": "constant", "value": "25"},
                            "max": {"kind": "constant", "value": "85"},
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 19},
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "swing_struct",
                                "output": "trend_state",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "fvg_zone",
                                "output": "bear_active",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "0"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "high",
                            "price_offset": 0,
                            "comparator": "GTE",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "fvg_zone",
                                "output": "bear_bottom",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "fvg_zone",
                                "output": "bear_mid",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "BETWEEN",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "vol_regime",
                                "output": "percentile",
                                "offset": 0,
                            },
                            "min": {"kind": "constant", "value": "25"},
                            "max": {"kind": "constant", "value": "85"},
                        },
                    ],
                },
                "long_exit": None,
                "short_exit": None,
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 2.4,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 1.0,
            "be_offset_pips": 0.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
        execution_guards={
            "session_start_utc": 7,
            "session_end_utc": 19,
            "max_spread_pips": 2.5,
            "max_spread_to_sl_ratio": 0.15,
        },
    ),
    StarterBlueprint(
        key="vwap_adx_exhaustion_reversion",
        name="Session VWAP + ADX Exhaustion Mean Reversion",
        description=(
            "Intraday fair-value reversion toward Session VWAP triggered on 1-sigma band "
            "re-entry when Wilder ADX is rolling over from exhaustion."
        ),
        market_regime="range",
        recommended_symbols=("EURUSD", "GBPUSD", "EURGBP"),
        recommended_timeframe="M15",
        rationale=(
            "Formalizes Bhatti (2026) ADX-conditioned VWAP exhaustion reversion using strictly "
            "causal session accumulators, ADX rollover gating, and VWAP mean exit."
        ),
        definition={
            "schema_version": 1,
            "base_timeframe": "M15",
            "supported_symbols": ["EURUSD", "GBPUSD", "EURGBP"],
            "indicators": [
                {"id": "vwap", "type": "SessionVWAP", "params": {"session_start_utc": 0}},
                {"id": "adx_14", "type": "ADX", "params": {"period": 14}},
                {"id": "rsi_14", "type": "RSI", "params": {"period": 14, "source": "close"}},
                {"id": "atr_14", "type": "ATR", "params": {"period": 14}},
            ],
            "rules": {
                "long_entry": {
                    "op": "AND",
                    "children": [
                        {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 19},
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "26"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "low",
                            "price_offset": 1,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "vwap",
                                "output": "lower_1sd",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "vwap",
                                "output": "lower_1sd",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "42"},
                        },
                    ],
                },
                "short_entry": {
                    "op": "AND",
                    "children": [
                        {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 19},
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "LT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "adx_14",
                                "output": "adx",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "26"},
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "high",
                            "price_offset": 1,
                            "comparator": "GT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "vwap",
                                "output": "upper_1sd",
                                "offset": 1,
                            },
                        },
                        {
                            "op": "PRICE_RELATION",
                            "price_field": "close",
                            "price_offset": 0,
                            "comparator": "LT",
                            "target": {
                                "kind": "indicator",
                                "indicator_id": "vwap",
                                "output": "upper_1sd",
                                "offset": 0,
                            },
                        },
                        {
                            "op": "GT",
                            "left": {
                                "kind": "indicator",
                                "indicator_id": "rsi_14",
                                "output": "value",
                                "offset": 0,
                            },
                            "right": {"kind": "constant", "value": "58"},
                        },
                    ],
                },
                "long_exit": {
                    "op": "PRICE_RELATION",
                    "price_field": "close",
                    "price_offset": 0,
                    "comparator": "GTE",
                    "target": {
                        "kind": "indicator",
                        "indicator_id": "vwap",
                        "output": "vwap",
                        "offset": 0,
                    },
                },
                "short_exit": {
                    "op": "PRICE_RELATION",
                    "price_field": "close",
                    "price_offset": 0,
                    "comparator": "LTE",
                    "target": {
                        "kind": "indicator",
                        "indicator_id": "vwap",
                        "output": "vwap",
                        "offset": 0,
                    },
                },
            },
            "conflict_policy": "skip",
        },
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 1.8,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 0.9,
            "be_offset_pips": 0.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
        execution_guards={
            "session_start_utc": 7,
            "session_end_utc": 19,
            "max_spread_pips": 2.0,
            "max_spread_to_sl_ratio": 0.12,
        },
    ),
)

_BLUEPRINTS_BY_KEY: dict[str, StarterBlueprint] = {bp.key: bp for bp in STARTER_BLUEPRINTS}


def get_blueprint(key: str) -> StarterBlueprint:
    bp = _BLUEPRINTS_BY_KEY.get(key)
    if bp is None:
        raise UnknownBlueprint(f"Unknown starter blueprint {key!r}")
    return bp
