"""Declarative Causal Rule AST, structural validator, warmup computation, and canonical hashing."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from strategies_service.domain.errors import InvalidDslDefinition

TIMEFRAMES: tuple[str, ...] = ("M5", "M15", "M30", "H1", "H4", "D1")
TIMEFRAME_MINUTES: dict[str, int] = {
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
}
HTF_TIMEFRAMES: tuple[str, ...] = ("M15", "M30", "H1", "H4", "D1")
PRICE_FIELDS: tuple[str, ...] = ("open", "high", "low", "close")
COMPARATORS: tuple[str, ...] = ("GT", "LT", "GTE", "LTE")

INDICATOR_OUTPUTS: dict[str, tuple[str, ...]] = {
    "EMA": ("value",),
    "SMA": ("value",),
    "RSI": ("value",),
    "ATR": ("value",),
    "ADX": ("adx", "plus_di", "minus_di"),
    "BollingerBands": ("upper", "middle", "lower", "bandwidth"),
    "DonchianChannel": ("high", "low", "middle"),
    "MACD": ("line", "signal", "hist"),
    "SessionRangeBox": ("high", "low", "midpoint", "is_ready"),
    "HigherTimeframeEMA": ("value",),
    "SwingPivotStructure": (
        "last_swing_high",
        "last_swing_low",
        "trend_state",
        "bos_confirmed",
        "choch_confirmed",
    ),
    "FairValueGap": (
        "bull_top",
        "bull_mid",
        "bull_bottom",
        "bull_active",
        "bear_top",
        "bear_mid",
        "bear_bottom",
        "bear_active",
    ),
    "SessionVWAP": ("vwap", "upper_1sd", "lower_1sd", "z_distance"),
    "AtrPercentileRegime": ("percentile", "atr_ratio"),
}

ALLOWED_OPS: tuple[str, ...] = (
    "AND",
    "OR",
    "NOT",
    "GT",
    "LT",
    "CROSSES_ABOVE",
    "CROSSES_BELOW",
    "BETWEEN",
    "IN_SESSION_UTC",
    "PRICE_RELATION",
)

INDICATOR_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")

MAX_INDICATORS = 12
MAX_AST_DEPTH = 6
MAX_AST_NODES = 64
MAX_LOOKBACK_OFFSET = 50
MAX_LOGICAL_CHILDREN = 16
CONSTANT_MIN = Decimal("-1000000")
CONSTANT_MAX = Decimal("1000000")
ATR_MULT_MIN = Decimal("-5")
ATR_MULT_MAX = Decimal("5")


@dataclass(frozen=True)
class IndicatorSpec:
    id: str
    type: str
    params: dict[str, Any]


@dataclass(frozen=True)
class AtrAdjustment:
    atr_indicator_id: str
    multiplier: Decimal


@dataclass(frozen=True)
class PriceFieldOperand:
    field: Literal["open", "high", "low", "close"]
    offset: int = 0
    atr_adjustment: AtrAdjustment | None = None
    kind: Literal["price"] = "price"


@dataclass(frozen=True)
class IndicatorOutputOperand:
    indicator_id: str
    output: str = "value"
    offset: int = 0
    atr_adjustment: AtrAdjustment | None = None
    kind: Literal["indicator"] = "indicator"


@dataclass(frozen=True)
class ConstantOperand:
    value: Decimal
    atr_adjustment: AtrAdjustment | None = None
    kind: Literal["constant"] = "constant"


Operand = PriceFieldOperand | IndicatorOutputOperand | ConstantOperand
SeriesOperand = PriceFieldOperand | IndicatorOutputOperand


@dataclass(frozen=True)
class AndNode:
    children: tuple[ConditionNode, ...]
    op: Literal["AND"] = "AND"


@dataclass(frozen=True)
class OrNode:
    children: tuple[ConditionNode, ...]
    op: Literal["OR"] = "OR"


@dataclass(frozen=True)
class NotNode:
    child: ConditionNode
    op: Literal["NOT"] = "NOT"


@dataclass(frozen=True)
class GtNode:
    left: Operand
    right: Operand
    op: Literal["GT"] = "GT"


@dataclass(frozen=True)
class LtNode:
    left: Operand
    right: Operand
    op: Literal["LT"] = "LT"


@dataclass(frozen=True)
class CrossesAboveNode:
    left: SeriesOperand
    right: Operand
    op: Literal["CROSSES_ABOVE"] = "CROSSES_ABOVE"


@dataclass(frozen=True)
class CrossesBelowNode:
    left: SeriesOperand
    right: Operand
    op: Literal["CROSSES_BELOW"] = "CROSSES_BELOW"


@dataclass(frozen=True)
class BetweenNode:
    target: Operand
    min: Operand
    max: Operand
    op: Literal["BETWEEN"] = "BETWEEN"


@dataclass(frozen=True)
class InSessionUtcNode:
    start_hour_utc: int
    end_hour_utc: int
    op: Literal["IN_SESSION_UTC"] = "IN_SESSION_UTC"


@dataclass(frozen=True)
class PriceRelationNode:
    price_field: Literal["open", "high", "low", "close"]
    price_offset: int
    comparator: Literal["GT", "LT", "GTE", "LTE"]
    target: Operand
    op: Literal["PRICE_RELATION"] = "PRICE_RELATION"


ConditionNode = (
    AndNode
    | OrNode
    | NotNode
    | GtNode
    | LtNode
    | CrossesAboveNode
    | CrossesBelowNode
    | BetweenNode
    | InSessionUtcNode
    | PriceRelationNode
)


@dataclass(frozen=True)
class RulesBlock:
    long_entry: ConditionNode | None = None
    short_entry: ConditionNode | None = None
    long_exit: ConditionNode | None = None
    short_exit: ConditionNode | None = None


@dataclass(frozen=True)
class StrategyDefinition:
    base_timeframe: str
    supported_symbols: tuple[str, ...]
    indicators: tuple[IndicatorSpec, ...]
    rules: RulesBlock
    schema_version: int = 1
    conflict_policy: Literal["skip"] = "skip"


@dataclass(frozen=True)
class DslValidationIssue:
    path: str
    code: str
    message: str


@dataclass(frozen=True)
class DslValidationResult:
    valid: bool
    warmup_bars: int
    definition_sha256: str | None
    node_count: int
    ast_depth: int
    warnings: list[str]
    errors: list[DslValidationIssue]
    rule_summary_en: str
    rule_summary_es: str
    definition: StrategyDefinition | None = None
    canonical_definition: dict[str, Any] | None = None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float, str)):
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    if not dec.is_finite():
        return None
    return dec


def _canonical_decimal_str(dec: Decimal) -> str:
    norm = dec.normalize()
    if norm == 0:
        return "0"
    return format(norm, "f")


def _canonical_value(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return _canonical_decimal_str(obj)
    if isinstance(obj, float):
        dec = _parse_decimal(obj)
        return _canonical_decimal_str(dec) if dec is not None else obj
    if isinstance(obj, dict):
        return {
            str(k): _canonical_value(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(obj, (list, tuple)):
        return [_canonical_value(x) for x in obj]
    return obj


def definition_to_dict(defn: StrategyDefinition) -> dict[str, Any]:
    """Serialize a validated ``StrategyDefinition`` to canonical JSON-safe dict."""
    return {
        "schema_version": defn.schema_version,
        "base_timeframe": defn.base_timeframe,
        "supported_symbols": list(defn.supported_symbols),
        "indicators": [
            {"id": ind.id, "type": ind.type, "params": _canonical_value(ind.params)}
            for ind in defn.indicators
        ],
        "rules": {
            "long_entry": _node_to_dict(defn.rules.long_entry),
            "short_entry": _node_to_dict(defn.rules.short_entry),
            "long_exit": _node_to_dict(defn.rules.long_exit),
            "short_exit": _node_to_dict(defn.rules.short_exit),
        },
        "conflict_policy": defn.conflict_policy,
    }


def _atr_adj_to_dict(adj: AtrAdjustment | None) -> dict[str, Any] | None:
    if adj is None:
        return None
    return {
        "atr_indicator_id": adj.atr_indicator_id,
        "multiplier": _canonical_decimal_str(adj.multiplier),
    }


def _operand_to_dict(op: Operand) -> dict[str, Any]:
    if isinstance(op, PriceFieldOperand):
        out: dict[str, Any] = {"kind": "price", "field": op.field, "offset": op.offset}
    elif isinstance(op, IndicatorOutputOperand):
        out = {
            "kind": "indicator",
            "indicator_id": op.indicator_id,
            "output": op.output,
            "offset": op.offset,
        }
    else:
        out = {"kind": "constant", "value": _canonical_decimal_str(op.value)}
    if op.atr_adjustment is not None:
        out["atr_adjustment"] = _atr_adj_to_dict(op.atr_adjustment)
    return out


def _node_to_dict(node: ConditionNode | None) -> dict[str, Any] | None:
    if node is None:
        return None
    if isinstance(node, (AndNode, OrNode)):
        return {"op": node.op, "children": [_node_to_dict(c) for c in node.children]}
    if isinstance(node, NotNode):
        return {"op": "NOT", "child": _node_to_dict(node.child)}
    if isinstance(node, (GtNode, LtNode, CrossesAboveNode, CrossesBelowNode)):
        return {
            "op": node.op,
            "left": _operand_to_dict(node.left),
            "right": _operand_to_dict(node.right),
        }
    if isinstance(node, BetweenNode):
        return {
            "op": "BETWEEN",
            "target": _operand_to_dict(node.target),
            "min": _operand_to_dict(node.min),
            "max": _operand_to_dict(node.max),
        }
    if isinstance(node, InSessionUtcNode):
        return {
            "op": "IN_SESSION_UTC",
            "start_hour_utc": node.start_hour_utc,
            "end_hour_utc": node.end_hour_utc,
        }
    return {
        "op": "PRICE_RELATION",
        "price_field": node.price_field,
        "price_offset": node.price_offset,
        "comparator": node.comparator,
        "target": _operand_to_dict(node.target),
    }


def compute_indicator_warmup(spec: IndicatorSpec, base_timeframe: str) -> int:
    """Compute causal warmup bars required for a single indicator on ``base_timeframe``."""
    p = spec.params
    t = spec.type
    if t == "EMA":
        return int(p["period"]) * 2
    if t == "SMA":
        return int(p["period"])
    if t == "RSI":
        return int(p["period"]) + 1
    if t == "ATR":
        return int(p["period"]) + 1
    if t == "ADX":
        return int(p["period"]) * 2
    if t == "BollingerBands":
        return int(p["period"])
    if t == "DonchianChannel":
        return int(p["period"])
    if t == "MACD":
        return int(p["slow_period"]) + int(p["signal_period"])
    if t == "SessionRangeBox":
        base_min = TIMEFRAME_MINUTES[base_timeframe]
        # ceil(48h / tf_hours) = ceil(2880 / base_min)
        bars_48h = (48 * 60 + base_min - 1) // base_min
        return max(24, bars_48h)
    if t == "HigherTimeframeEMA":
        base_min = TIMEFRAME_MINUTES[base_timeframe]
        htf_min = TIMEFRAME_MINUTES[p["htf"]]
        return (int(p["period"]) * 2 * htf_min + base_min - 1) // base_min
    if t == "SwingPivotStructure":
        return int(p["left_bars"]) + int(p["right_lag"]) + 1
    if t == "FairValueGap":
        return max(int(p["atr_period"]) + 1, 3)
    if t == "SessionVWAP":
        base_min = TIMEFRAME_MINUTES[base_timeframe]
        bars_24h = (24 * 60 + base_min - 1) // base_min
        return max(12, bars_24h)
    if t == "AtrPercentileRegime":
        return int(p["atr_period"]) + int(p["rank_window"])
    raise InvalidDslDefinition(f"Unknown indicator type {t!r}")


def _operand_warmup(
    op: Operand, ind_warmups: dict[str, int], *, apply_price_offset_to_atr: int = 0
) -> int:
    if isinstance(op, ConstantOperand):
        base = 0
        op_offset = apply_price_offset_to_atr
    elif isinstance(op, PriceFieldOperand):
        base = 1 + op.offset
        op_offset = op.offset
    else:
        base = ind_warmups[op.indicator_id] + op.offset
        op_offset = op.offset

    if op.atr_adjustment is not None:
        atr_w = ind_warmups[op.atr_adjustment.atr_indicator_id]
        base = max(base, atr_w + op_offset)
        if apply_price_offset_to_atr > 0:
            base = max(base, atr_w + apply_price_offset_to_atr)
    return base


def _node_warmup(node: ConditionNode, ind_warmups: dict[str, int]) -> int:
    if isinstance(node, (AndNode, OrNode)):
        return max((_node_warmup(c, ind_warmups) for c in node.children), default=1)
    if isinstance(node, NotNode):
        return _node_warmup(node.child, ind_warmups)
    if isinstance(node, InSessionUtcNode):
        return 1
    if isinstance(node, (GtNode, LtNode)):
        return max(
            _operand_warmup(node.left, ind_warmups),
            _operand_warmup(node.right, ind_warmups),
        )
    if isinstance(node, BetweenNode):
        return max(
            _operand_warmup(node.target, ind_warmups),
            _operand_warmup(node.min, ind_warmups),
            _operand_warmup(node.max, ind_warmups),
        )
    if isinstance(node, PriceRelationNode):
        return max(
            1 + node.price_offset,
            _operand_warmup(node.target, ind_warmups, apply_price_offset_to_atr=node.price_offset),
        )
    # CROSSES_ABOVE / CROSSES_BELOW require +1 causal bar on BOTH operands
    return max(
        _operand_warmup(node.left, ind_warmups) + 1,
        _operand_warmup(node.right, ind_warmups) + 1,
    )


def compute_definition_warmup_bars(defn: StrategyDefinition) -> int:
    ind_warmups = {
        ind.id: compute_indicator_warmup(ind, defn.base_timeframe) for ind in defn.indicators
    }
    roots = [
        r
        for r in (
            defn.rules.long_entry,
            defn.rules.short_entry,
            defn.rules.long_exit,
            defn.rules.short_exit,
        )
        if r is not None
    ]
    return max(1, max((_node_warmup(r, ind_warmups) for r in roots), default=1))


def compute_definition_sha256(
    definition: StrategyDefinition | dict[str, Any],
    *,
    risk_config: dict[str, Any] | None = None,
    execution_guards: dict[str, Any] | None = None,
) -> str:
    """Compute canonical sorted-JSON SHA-256 over definition, risk_config, and execution_guards."""
    if isinstance(definition, StrategyDefinition):
        def_dict = definition_to_dict(definition)
    else:
        parsed = parse_strategy_definition(definition)
        def_dict = definition_to_dict(parsed)

    payload = {
        "definition": _canonical_value(def_dict),
        "risk_config": _canonical_value(risk_config) if risk_config is not None else None,
        "execution_guards": (
            _canonical_value(execution_guards) if execution_guards is not None else None
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _format_operand(op: Operand) -> str:
    if isinstance(op, PriceFieldOperand):
        base = f"{op.field}[{op.offset}]" if op.offset > 0 else op.field
    elif isinstance(op, IndicatorOutputOperand):
        ref = f"{op.indicator_id}.{op.output}"
        base = f"{ref}[{op.offset}]" if op.offset > 0 else ref
    else:
        base = _canonical_decimal_str(op.value)
    if op.atr_adjustment is not None:
        m = op.atr_adjustment.multiplier
        sign = "+" if m >= 0 else "-"
        base = (
            f"({base} {sign} {_canonical_decimal_str(abs(m))}*{op.atr_adjustment.atr_indicator_id})"
        )
    return base


_COMP_SYM = {"GT": ">", "LT": "<", "GTE": ">=", "LTE": "<="}


def _format_node(node: ConditionNode, lang: Literal["en", "es"]) -> str:
    if isinstance(node, AndNode):
        joiner = " AND " if lang == "en" else " Y "
        return "(" + joiner.join(_format_node(c, lang) for c in node.children) + ")"
    if isinstance(node, OrNode):
        joiner = " OR " if lang == "en" else " O "
        return "(" + joiner.join(_format_node(c, lang) for c in node.children) + ")"
    if isinstance(node, NotNode):
        prefix = "NOT " if lang == "en" else "NO "
        return f"{prefix}({_format_node(node.child, lang)})"
    if isinstance(node, GtNode):
        return f"{_format_operand(node.left)} > {_format_operand(node.right)}"
    if isinstance(node, LtNode):
        return f"{_format_operand(node.left)} < {_format_operand(node.right)}"
    if isinstance(node, CrossesAboveNode):
        verb = "crosses above" if lang == "en" else "cruza por encima de"
        return f"{_format_operand(node.left)} {verb} {_format_operand(node.right)}"
    if isinstance(node, CrossesBelowNode):
        verb = "crosses below" if lang == "en" else "cruza por debajo de"
        return f"{_format_operand(node.left)} {verb} {_format_operand(node.right)}"
    if isinstance(node, BetweenNode):
        if lang == "en":
            return (
                f"{_format_operand(node.target)} between "
                f"{_format_operand(node.min)} and {_format_operand(node.max)}"
            )
        return (
            f"{_format_operand(node.target)} entre "
            f"{_format_operand(node.min)} y {_format_operand(node.max)}"
        )
    if isinstance(node, InSessionUtcNode):
        if lang == "en":
            return f"in UTC session {node.start_hour_utc:02d}:00..{node.end_hour_utc:02d}:00"
        return f"en sesion UTC {node.start_hour_utc:02d}:00..{node.end_hour_utc:02d}:00"
    price_lbl = (
        f"{node.price_field}[{node.price_offset}]" if node.price_offset > 0 else node.price_field
    )
    return f"{price_lbl} {_COMP_SYM[node.comparator]} {_format_operand(node.target)}"


def format_rule_summaries(defn: StrategyDefinition) -> tuple[str, str]:
    """Generate deterministic EN and ES summaries directly from the validated AST."""
    parts_en: list[str] = []
    parts_es: list[str] = []
    mapping = (
        ("long_entry", "Long entry", "Entrada larga"),
        ("short_entry", "Short entry", "Entrada corta"),
        ("long_exit", "Long exit", "Salida larga"),
        ("short_exit", "Short exit", "Salida corta"),
    )
    for attr, lbl_en, lbl_es in mapping:
        node = getattr(defn.rules, attr)
        if node is not None:
            parts_en.append(f"{lbl_en}: {_format_node(node, 'en')}")
            parts_es.append(f"{lbl_es}: {_format_node(node, 'es')}")
    return ". ".join(parts_en), ". ".join(parts_es)


class StrategyAstValidator:
    """Validates raw StrategyDefinition JSON against closed allowlists and safety bounds."""

    def validate(
        self,
        raw_definition: dict[str, Any],
        *,
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> DslValidationResult:
        errors: list[DslValidationIssue] = []
        warnings: list[str] = []

        if not isinstance(raw_definition, dict):
            errors.append(
                DslValidationIssue("definition", "INVALID_TYPE", "definition must be a JSON object")
            )
            return DslValidationResult(
                valid=False,
                warmup_bars=0,
                definition_sha256=None,
                node_count=0,
                ast_depth=0,
                warnings=[],
                errors=errors,
                rule_summary_en="",
                rule_summary_es="",
            )

        schema_version = raw_definition.get("schema_version", 1)
        if not _is_int(schema_version) or schema_version != 1:
            errors.append(
                DslValidationIssue(
                    "schema_version", "INVALID_SCHEMA_VERSION", "schema_version must be 1"
                )
            )
            schema_version = 1

        base_tf = raw_definition.get("base_timeframe")
        if not isinstance(base_tf, str) or base_tf not in TIMEFRAMES:
            errors.append(
                DslValidationIssue(
                    "base_timeframe",
                    "INVALID_TIMEFRAME",
                    f"base_timeframe must be one of {', '.join(TIMEFRAMES)}",
                )
            )
            base_tf_valid = False
        else:
            base_tf_valid = True

        raw_symbols = raw_definition.get("supported_symbols")
        symbols: list[str] = []
        if not isinstance(raw_symbols, list) or not raw_symbols:
            errors.append(
                DslValidationIssue(
                    "supported_symbols",
                    "INVALID_SYMBOLS",
                    "supported_symbols must be a non-empty list of symbol names",
                )
            )
        else:
            for idx, sym in enumerate(raw_symbols):
                if not isinstance(sym, str) or not SYMBOL_RE.match(sym.strip()):
                    errors.append(
                        DslValidationIssue(
                            f"supported_symbols[{idx}]",
                            "INVALID_SYMBOL",
                            "Symbol must be 1..32 alphanumeric/._- characters",
                        )
                    )
                else:
                    norm_sym = sym.strip().upper()
                    if norm_sym not in symbols:
                        symbols.append(norm_sym)

        conflict_policy = raw_definition.get("conflict_policy", "skip")
        if conflict_policy != "skip":
            errors.append(
                DslValidationIssue(
                    "conflict_policy",
                    "INVALID_CONFLICT_POLICY",
                    "conflict_policy must be 'skip'",
                )
            )
            conflict_policy = "skip"

        raw_indicators = raw_definition.get("indicators")
        indicators: list[IndicatorSpec] = []
        ind_by_id: dict[str, IndicatorSpec] = {}
        if not isinstance(raw_indicators, list):
            errors.append(
                DslValidationIssue("indicators", "INVALID_INDICATORS", "indicators must be a list")
            )
        else:
            if len(raw_indicators) > MAX_INDICATORS:
                errors.append(
                    DslValidationIssue(
                        "indicators",
                        "MAX_INDICATORS_EXCEEDED",
                        f"At most {MAX_INDICATORS} indicators are allowed",
                    )
                )
            for idx, item in enumerate(raw_indicators):
                ind = self._validate_indicator(
                    item,
                    f"indicators[{idx}]",
                    base_tf if base_tf_valid else None,
                    ind_by_id,
                    errors,
                )
                if ind is not None:
                    indicators.append(ind)
                    ind_by_id[ind.id] = ind

        raw_rules = raw_definition.get("rules")
        parsed_rules: dict[str, ConditionNode | None] = {
            "long_entry": None,
            "short_entry": None,
            "long_exit": None,
            "short_exit": None,
        }
        node_count = 0
        max_depth = 0
        if not isinstance(raw_rules, dict):
            errors.append(DslValidationIssue("rules", "INVALID_RULES", "rules must be an object"))
        else:
            unknown_rule_keys = set(raw_rules) - set(parsed_rules)
            for uk in sorted(unknown_rule_keys):
                errors.append(
                    DslValidationIssue(
                        f"rules.{uk}", "UNKNOWN_RULE_SLOT", f"Unknown rule slot {uk!r}"
                    )
                )
            for slot in ("long_entry", "short_entry", "long_exit", "short_exit"):
                raw_node = raw_rules.get(slot)
                if raw_node is None:
                    continue
                node, n_cnt, n_depth = self._validate_node(
                    raw_node, f"rules.{slot}", depth=1, ind_by_id=ind_by_id, errors=errors
                )
                parsed_rules[slot] = node
                node_count += n_cnt
                max_depth = max(max_depth, n_depth)

            if raw_rules.get("long_entry") is None and raw_rules.get("short_entry") is None:
                errors.append(
                    DslValidationIssue(
                        "rules",
                        "MISSING_ENTRY_RULE",
                        "At least one of long_entry or short_entry must be defined",
                    )
                )

        if node_count > MAX_AST_NODES:
            errors.append(
                DslValidationIssue(
                    "rules",
                    "MAX_AST_NODES_EXCEEDED",
                    f"AST node count {node_count} exceeds maximum {MAX_AST_NODES}",
                )
            )

        if errors:
            return DslValidationResult(
                valid=False,
                warmup_bars=0,
                definition_sha256=None,
                node_count=node_count,
                ast_depth=max_depth,
                warnings=[],
                errors=errors,
                rule_summary_en="",
                rule_summary_es="",
            )

        defn = StrategyDefinition(
            schema_version=1,
            base_timeframe=str(base_tf),
            supported_symbols=tuple(symbols),
            indicators=tuple(indicators),
            rules=RulesBlock(
                long_entry=parsed_rules["long_entry"],
                short_entry=parsed_rules["short_entry"],
                long_exit=parsed_rules["long_exit"],
                short_exit=parsed_rules["short_exit"],
            ),
            conflict_policy="skip",
        )
        warmup_bars = compute_definition_warmup_bars(defn)
        canonical_def = definition_to_dict(defn)
        sha256 = compute_definition_sha256(
            defn, risk_config=risk_config, execution_guards=execution_guards
        )
        summary_en, summary_es = format_rule_summaries(defn)

        if execution_guards is not None:
            ratio = _parse_decimal(execution_guards.get("max_spread_to_sl_ratio"))
            if ratio is not None and ratio > Decimal("0.15"):
                warnings.append(
                    f"max_spread_to_sl_ratio ({_canonical_decimal_str(ratio)}) exceeds recommended 0.15 threshold"
                )
        if defn.rules.short_entry is None:
            warnings.append("short_entry is null; strategy will only take long positions")
        if defn.rules.long_entry is None:
            warnings.append("long_entry is null; strategy will only take short positions")
        if warmup_bars > 250:
            warnings.append(
                f"High warmup_bars ({warmup_bars}); ensure market history includes sufficient lookback candles"
            )
        if (
            risk_config is not None
            and risk_config.get("sl_mode") == "atr_multiple"
            and not any(ind.type == "ATR" for ind in defn.indicators)
        ):
            warnings.append(
                "risk_config uses atr_multiple SL without a declared ATR indicator; fallback ATR(14) applies"
            )

        return DslValidationResult(
            valid=True,
            warmup_bars=warmup_bars,
            definition_sha256=sha256,
            node_count=node_count,
            ast_depth=max_depth,
            warnings=warnings,
            errors=[],
            rule_summary_en=summary_en,
            rule_summary_es=summary_es,
            definition=defn,
            canonical_definition=canonical_def,
        )

    def validate_or_raise(
        self,
        raw_definition: dict[str, Any],
        *,
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> DslValidationResult:
        res = self.validate(
            raw_definition, risk_config=risk_config, execution_guards=execution_guards
        )
        if not res.valid:
            details = [{"path": e.path, "code": e.code, "message": e.message} for e in res.errors]
            first = res.errors[0]
            raise InvalidDslDefinition(f"{first.path}: {first.message}", details=details)
        return res

    def _validate_indicator(
        self,
        raw: Any,
        path: str,
        base_tf: str | None,
        existing: dict[str, IndicatorSpec],
        errors: list[DslValidationIssue],
    ) -> IndicatorSpec | None:
        if not isinstance(raw, dict):
            errors.append(
                DslValidationIssue(path, "INVALID_INDICATOR", "Indicator must be an object")
            )
            return None
        ind_id = raw.get("id")
        if not isinstance(ind_id, str) or not INDICATOR_ID_RE.match(ind_id):
            errors.append(
                DslValidationIssue(
                    f"{path}.id",
                    "INVALID_INDICATOR_ID",
                    "Indicator id must match ^[a-z][a-z0-9_]{1,31}$",
                )
            )
            ind_id = ""
        elif ind_id in existing:
            errors.append(
                DslValidationIssue(
                    f"{path}.id",
                    "DUPLICATE_INDICATOR_ID",
                    f"Duplicate indicator id {ind_id!r}",
                )
            )

        ind_type = raw.get("type")
        if not isinstance(ind_type, str) or ind_type not in INDICATOR_OUTPUTS:
            errors.append(
                DslValidationIssue(
                    f"{path}.type",
                    "UNKNOWN_INDICATOR_TYPE",
                    f"Unknown indicator type {ind_type!r}",
                )
            )
            return None

        raw_params = raw.get("params")
        if raw_params is None:
            raw_params = {}
        if not isinstance(raw_params, dict):
            errors.append(
                DslValidationIssue(f"{path}.params", "INVALID_PARAMS", "params must be an object")
            )
            return None

        clean_params = self._validate_indicator_params(
            ind_type, raw_params, f"{path}.params", base_tf, errors
        )
        if not ind_id or clean_params is None:
            return None
        return IndicatorSpec(id=ind_id, type=ind_type, params=clean_params)

    def _validate_indicator_params(
        self,
        ind_type: str,
        raw: dict[str, Any],
        path: str,
        base_tf: str | None,
        errors: list[DslValidationIssue],
    ) -> dict[str, Any] | None:
        err_before = len(errors)

        def check_unknown(allowed: set[str]) -> None:
            for k in sorted(set(raw) - allowed):
                errors.append(
                    DslValidationIssue(f"{path}.{k}", "UNKNOWN_PARAM", f"Unsupported param {k!r}")
                )

        def req_int(key: str, lo: int, hi: int, default: int | None = None) -> int:
            val = raw.get(key, default)
            if val is None or not _is_int(val):
                errors.append(
                    DslValidationIssue(
                        f"{path}.{key}", "INVALID_PARAM", f"{key} must be an integer"
                    )
                )
                return lo
            if val < lo or val > hi:
                errors.append(
                    DslValidationIssue(
                        f"{path}.{key}",
                        "PARAM_OUT_OF_RANGE",
                        f"{key} must be between {lo} and {hi}",
                    )
                )
            return int(val)

        def opt_source(allowed: tuple[str, ...], default: str = "close") -> str:
            val = raw.get("source", default)
            if not isinstance(val, str) or val not in allowed:
                errors.append(
                    DslValidationIssue(
                        f"{path}.source",
                        "INVALID_PARAM",
                        f"source must be one of {', '.join(allowed)}",
                    )
                )
                return default
            return val

        def req_float(key: str, lo: Decimal, hi: Decimal, default: float) -> float:
            raw_val = raw.get(key, default)
            dec = _parse_decimal(raw_val)
            if dec is None or dec < lo or dec > hi:
                errors.append(
                    DslValidationIssue(
                        f"{path}.{key}",
                        "PARAM_OUT_OF_RANGE",
                        f"{key} must be between {_canonical_decimal_str(lo)} and {_canonical_decimal_str(hi)}",
                    )
                )
                return default
            return float(dec)

        clean: dict[str, Any] = {}
        if ind_type in ("EMA", "SMA"):
            check_unknown({"period", "source"})
            clean["period"] = req_int("period", 2, 500)
            clean["source"] = opt_source(("open", "high", "low", "close"), "close")
        elif ind_type == "RSI":
            check_unknown({"period", "source"})
            clean["period"] = req_int("period", 2, 100)
            clean["source"] = opt_source(("close", "hlc3"), "close")
        elif ind_type in ("ATR", "ADX"):
            check_unknown({"period"})
            clean["period"] = req_int("period", 2, 100)
        elif ind_type == "BollingerBands":
            check_unknown({"period", "std_dev", "source"})
            clean["period"] = req_int("period", 5, 200, default=20)
            sd_raw = raw.get("std_dev", 2.0)
            sd_dec = _parse_decimal(sd_raw)
            if sd_dec is None or sd_dec < Decimal("0.5") or sd_dec > Decimal("5.0"):
                errors.append(
                    DslValidationIssue(
                        f"{path}.std_dev",
                        "PARAM_OUT_OF_RANGE",
                        "std_dev must be between 0.5 and 5.0",
                    )
                )
                clean["std_dev"] = 2.0
            else:
                clean["std_dev"] = float(sd_dec)
            clean["source"] = opt_source(("close",), "close")
        elif ind_type == "DonchianChannel":
            check_unknown({"period"})
            clean["period"] = req_int("period", 2, 200, default=20)
        elif ind_type == "MACD":
            check_unknown({"fast_period", "slow_period", "signal_period"})
            fast = req_int("fast_period", 2, 100, default=12)
            slow = req_int("slow_period", 5, 250, default=26)
            sig = req_int("signal_period", 2, 50, default=9)
            if slow <= fast:
                errors.append(
                    DslValidationIssue(
                        f"{path}.slow_period",
                        "INVALID_PARAM",
                        "slow_period must be strictly greater than fast_period",
                    )
                )
            clean["fast_period"] = fast
            clean["slow_period"] = slow
            clean["signal_period"] = sig
        elif ind_type == "SessionRangeBox":
            check_unknown({"session_start_utc", "session_end_utc"})
            s_hr = req_int("session_start_utc", 0, 23)
            e_hr = req_int("session_end_utc", 0, 23)
            if s_hr == e_hr:
                errors.append(
                    DslValidationIssue(
                        f"{path}.session_end_utc",
                        "INVALID_SESSION_RANGE",
                        "session_start_utc and session_end_utc must differ",
                    )
                )
            if base_tf == "D1":
                errors.append(
                    DslValidationIssue(
                        path,
                        "INVALID_TIMEFRAME_FOR_SESSION_BOX",
                        "SessionRangeBox is not supported when base_timeframe is D1",
                    )
                )
            clean["session_start_utc"] = s_hr
            clean["session_end_utc"] = e_hr
        elif ind_type == "HigherTimeframeEMA":
            check_unknown({"htf", "period", "source"})
            htf = raw.get("htf")
            if not isinstance(htf, str) or htf not in HTF_TIMEFRAMES:
                errors.append(
                    DslValidationIssue(
                        f"{path}.htf",
                        "INVALID_PARAM",
                        f"htf must be one of {', '.join(HTF_TIMEFRAMES)}",
                    )
                )
            elif base_tf is not None and TIMEFRAME_MINUTES[htf] <= TIMEFRAME_MINUTES[base_tf]:
                errors.append(
                    DslValidationIssue(
                        f"{path}.htf",
                        "INVALID_HTF_ORDER",
                        f"HigherTimeframeEMA htf ({htf}) must be strictly greater than base_timeframe ({base_tf})",
                    )
                )
            clean["htf"] = str(htf)
            clean["period"] = req_int("period", 2, 200)
            clean["source"] = opt_source(("close",), "close")
        elif ind_type == "SwingPivotStructure":
            check_unknown({"left_bars", "right_lag"})
            clean["left_bars"] = req_int("left_bars", 3, 20, default=5)
            clean["right_lag"] = req_int("right_lag", 2, 10, default=3)
        elif ind_type == "FairValueGap":
            check_unknown({"min_body_atr", "max_age_bars", "atr_period"})
            clean["min_body_atr"] = req_float("min_body_atr", Decimal("0.2"), Decimal("3.0"), 0.75)
            clean["max_age_bars"] = req_int("max_age_bars", 5, 100, default=30)
            clean["atr_period"] = req_int("atr_period", 5, 50, default=14)
        elif ind_type == "SessionVWAP":
            check_unknown({"session_start_utc"})
            clean["session_start_utc"] = req_int("session_start_utc", 0, 23, default=0)
            if base_tf == "D1":
                errors.append(
                    DslValidationIssue(
                        path,
                        "INVALID_TIMEFRAME_FOR_SESSION_VWAP",
                        "SessionVWAP is not supported when base_timeframe is D1",
                    )
                )
        elif ind_type == "AtrPercentileRegime":
            check_unknown({"atr_period", "rank_window"})
            clean["atr_period"] = req_int("atr_period", 5, 50, default=14)
            clean["rank_window"] = req_int("rank_window", 20, 500, default=100)

        return None if len(errors) > err_before else clean

    def _validate_node(
        self,
        raw: Any,
        path: str,
        *,
        depth: int,
        ind_by_id: dict[str, IndicatorSpec],
        errors: list[DslValidationIssue],
    ) -> tuple[ConditionNode | None, int, int]:
        if depth > MAX_AST_DEPTH:
            errors.append(
                DslValidationIssue(
                    path,
                    "MAX_AST_DEPTH_EXCEEDED",
                    f"AST depth exceeds maximum {MAX_AST_DEPTH}",
                )
            )
            return None, 1, depth

        if not isinstance(raw, dict):
            errors.append(
                DslValidationIssue(path, "INVALID_NODE", "Condition node must be an object")
            )
            return None, 1, depth

        op = raw.get("op")
        if not isinstance(op, str) or op not in ALLOWED_OPS:
            errors.append(
                DslValidationIssue(f"{path}.op", "UNKNOWN_OPERATOR", f"Unknown operator {op!r}")
            )
            return None, 1, depth

        if op in ("AND", "OR"):
            raw_children = raw.get("children")
            if not isinstance(raw_children, list) or not (
                1 <= len(raw_children) <= MAX_LOGICAL_CHILDREN
            ):
                errors.append(
                    DslValidationIssue(
                        f"{path}.children",
                        "INVALID_CHILDREN",
                        f"{op} requires 1..{MAX_LOGICAL_CHILDREN} child conditions",
                    )
                )
                return None, 1, depth
            children: list[ConditionNode] = []
            total_nodes = 1
            max_d = depth
            for idx, child_raw in enumerate(raw_children):
                c_node, c_cnt, c_depth = self._validate_node(
                    child_raw,
                    f"{path}.children[{idx}]",
                    depth=depth + 1,
                    ind_by_id=ind_by_id,
                    errors=errors,
                )
                total_nodes += c_cnt
                max_d = max(max_d, c_depth)
                if c_node is not None:
                    children.append(c_node)
            if len(children) != len(raw_children):
                return None, total_nodes, max_d
            cls = AndNode if op == "AND" else OrNode
            return cls(children=tuple(children)), total_nodes, max_d

        if op == "NOT":
            child_raw = raw.get("child")
            c_node, c_cnt, c_depth = self._validate_node(
                child_raw, f"{path}.child", depth=depth + 1, ind_by_id=ind_by_id, errors=errors
            )
            if c_node is None:
                return None, 1 + c_cnt, c_depth
            return NotNode(child=c_node), 1 + c_cnt, c_depth

        if op in ("GT", "LT"):
            left = self._validate_operand(raw.get("left"), f"{path}.left", ind_by_id, errors)
            right = self._validate_operand(raw.get("right"), f"{path}.right", ind_by_id, errors)
            if left is None or right is None:
                return None, 1, depth
            cls2 = GtNode if op == "GT" else LtNode
            return cls2(left=left, right=right), 1, depth

        if op in ("CROSSES_ABOVE", "CROSSES_BELOW"):
            left = self._validate_operand(raw.get("left"), f"{path}.left", ind_by_id, errors)
            if isinstance(left, ConstantOperand):
                errors.append(
                    DslValidationIssue(
                        f"{path}.left",
                        "INVALID_CROSS_OPERAND",
                        f"{op}.left must be a price or indicator series operand",
                    )
                )
                left = None
            right = self._validate_operand(raw.get("right"), f"{path}.right", ind_by_id, errors)
            if left is None or right is None:
                return None, 1, depth
            cls3 = CrossesAboveNode if op == "CROSSES_ABOVE" else CrossesBelowNode
            return cls3(left=left, right=right), 1, depth

        if op == "BETWEEN":
            target = self._validate_operand(raw.get("target"), f"{path}.target", ind_by_id, errors)
            min_op = self._validate_operand(raw.get("min"), f"{path}.min", ind_by_id, errors)
            max_op = self._validate_operand(raw.get("max"), f"{path}.max", ind_by_id, errors)
            if (
                isinstance(min_op, ConstantOperand)
                and isinstance(max_op, ConstantOperand)
                and min_op.atr_adjustment is None
                and max_op.atr_adjustment is None
                and min_op.value > max_op.value
            ):
                errors.append(
                    DslValidationIssue(
                        f"{path}.min", "INVALID_RANGE", "BETWEEN min constant must be <= max"
                    )
                )
                return None, 1, depth
            if target is None or min_op is None or max_op is None:
                return None, 1, depth
            return BetweenNode(target=target, min=min_op, max=max_op), 1, depth

        if op == "IN_SESSION_UTC":
            start_hr = raw.get("start_hour_utc")
            end_hr = raw.get("end_hour_utc")
            valid_hrs = True
            if not _is_int(start_hr) or not (0 <= start_hr <= 23):
                errors.append(
                    DslValidationIssue(
                        f"{path}.start_hour_utc",
                        "INVALID_HOUR",
                        "start_hour_utc must be an integer 0..23",
                    )
                )
                valid_hrs = False
            if not _is_int(end_hr) or not (0 <= end_hr <= 23):
                errors.append(
                    DslValidationIssue(
                        f"{path}.end_hour_utc",
                        "INVALID_HOUR",
                        "end_hour_utc must be an integer 0..23",
                    )
                )
                valid_hrs = False
            if not valid_hrs:
                return None, 1, depth
            assert isinstance(start_hr, int) and isinstance(end_hr, int)
            return InSessionUtcNode(start_hour_utc=start_hr, end_hour_utc=end_hr), 1, depth

        # PRICE_RELATION
        p_field = raw.get("price_field")
        if p_field not in PRICE_FIELDS:
            errors.append(
                DslValidationIssue(
                    f"{path}.price_field",
                    "INVALID_PRICE_FIELD",
                    f"price_field must be one of {', '.join(PRICE_FIELDS)}",
                )
            )
        p_offset = raw.get("price_offset", 0)
        if not _is_int(p_offset) or not (0 <= p_offset <= MAX_LOOKBACK_OFFSET):
            errors.append(
                DslValidationIssue(
                    f"{path}.price_offset",
                    "INVALID_OFFSET",
                    f"price_offset must be an integer between 0 and {MAX_LOOKBACK_OFFSET}",
                )
            )
        comp = raw.get("comparator")
        if comp not in COMPARATORS:
            errors.append(
                DslValidationIssue(
                    f"{path}.comparator",
                    "INVALID_COMPARATOR",
                    f"comparator must be one of {', '.join(COMPARATORS)}",
                )
            )
        target_op = self._validate_operand(raw.get("target"), f"{path}.target", ind_by_id, errors)
        if (
            p_field not in PRICE_FIELDS
            or not _is_int(p_offset)
            or not (0 <= p_offset <= MAX_LOOKBACK_OFFSET)
            or comp not in COMPARATORS
            or target_op is None
        ):
            return None, 1, depth
        return (
            PriceRelationNode(
                price_field=p_field,  # type: ignore[arg-type]
                price_offset=int(p_offset),
                comparator=comp,  # type: ignore[arg-type]
                target=target_op,
            ),
            1,
            depth,
        )

    def _validate_operand(
        self,
        raw: Any,
        path: str,
        ind_by_id: dict[str, IndicatorSpec],
        errors: list[DslValidationIssue],
    ) -> Operand | None:
        if not isinstance(raw, dict):
            errors.append(DslValidationIssue(path, "INVALID_OPERAND", "Operand must be an object"))
            return None

        atr_adj: AtrAdjustment | None = None
        if raw.get("atr_adjustment") is not None:
            atr_adj = self._validate_atr_adjustment(
                raw["atr_adjustment"], f"{path}.atr_adjustment", ind_by_id, errors
            )

        kind = raw.get("kind")
        if kind == "price":
            field = raw.get("field")
            offset = raw.get("offset", 0)
            ok_field = isinstance(field, str) and field in PRICE_FIELDS
            if not ok_field:
                errors.append(
                    DslValidationIssue(
                        f"{path}.field",
                        "INVALID_PRICE_FIELD",
                        f"field must be one of {', '.join(PRICE_FIELDS)}",
                    )
                )
            ok_offset = _is_int(offset) and (0 <= offset <= MAX_LOOKBACK_OFFSET)
            if not ok_offset:
                errors.append(
                    DslValidationIssue(
                        f"{path}.offset",
                        "INVALID_OFFSET",
                        f"offset must be an integer between 0 and {MAX_LOOKBACK_OFFSET}",
                    )
                )
            if (
                not ok_field
                or not ok_offset
                or (raw.get("atr_adjustment") is not None and atr_adj is None)
            ):
                return None
            return PriceFieldOperand(
                field=field,  # type: ignore[arg-type]
                offset=int(offset),
                atr_adjustment=atr_adj,
            )

        if kind == "indicator":
            ind_id = raw.get("indicator_id")
            output = raw.get("output", "value")
            offset = raw.get("offset", 0)
            ind = ind_by_id.get(ind_id) if isinstance(ind_id, str) else None
            if ind is None:
                errors.append(
                    DslValidationIssue(
                        f"{path}.indicator_id",
                        "UNKNOWN_INDICATOR_REF",
                        f"Unknown indicator_id {ind_id!r}",
                    )
                )
                return None
            allowed_outs = INDICATOR_OUTPUTS[ind.type]
            ok_out = isinstance(output, str) and output in allowed_outs
            if not ok_out:
                errors.append(
                    DslValidationIssue(
                        f"{path}.output",
                        "UNKNOWN_INDICATOR_OUTPUT",
                        f"Output {output!r} is not valid for {ind.type} (allowed: {', '.join(allowed_outs)})",
                    )
                )
            ok_offset = _is_int(offset) and (0 <= offset <= MAX_LOOKBACK_OFFSET)
            if not ok_offset:
                errors.append(
                    DslValidationIssue(
                        f"{path}.offset",
                        "INVALID_OFFSET",
                        f"offset must be an integer between 0 and {MAX_LOOKBACK_OFFSET}",
                    )
                )
            if (
                not ok_out
                or not ok_offset
                or (raw.get("atr_adjustment") is not None and atr_adj is None)
            ):
                return None
            return IndicatorOutputOperand(
                indicator_id=ind.id,
                output=str(output),
                offset=int(offset),
                atr_adjustment=atr_adj,
            )

        if kind == "constant":
            val = _parse_decimal(raw.get("value"))
            if val is None or val < CONSTANT_MIN or val > CONSTANT_MAX:
                errors.append(
                    DslValidationIssue(
                        f"{path}.value",
                        "INVALID_CONSTANT",
                        f"Constant value must be a finite number in [{CONSTANT_MIN}, {CONSTANT_MAX}]",
                    )
                )
                return None
            if raw.get("atr_adjustment") is not None and atr_adj is None:
                return None
            return ConstantOperand(value=val, atr_adjustment=atr_adj)

        errors.append(
            DslValidationIssue(
                f"{path}.kind",
                "UNKNOWN_OPERAND_KIND",
                "Operand kind must be 'price', 'indicator', or 'constant'",
            )
        )
        return None

    def _validate_atr_adjustment(
        self,
        raw: Any,
        path: str,
        ind_by_id: dict[str, IndicatorSpec],
        errors: list[DslValidationIssue],
    ) -> AtrAdjustment | None:
        if not isinstance(raw, dict):
            errors.append(
                DslValidationIssue(
                    path, "INVALID_ATR_ADJUSTMENT", "atr_adjustment must be an object"
                )
            )
            return None
        atr_id = raw.get("atr_indicator_id")
        ind = ind_by_id.get(atr_id) if isinstance(atr_id, str) else None
        ok_id = ind is not None and ind.type == "ATR"
        if not ok_id:
            errors.append(
                DslValidationIssue(
                    f"{path}.atr_indicator_id",
                    "INVALID_ATR_REF",
                    f"atr_indicator_id {atr_id!r} must reference a declared ATR indicator",
                )
            )
        mult = _parse_decimal(raw.get("multiplier"))
        ok_mult = mult is not None and ATR_MULT_MIN <= mult <= ATR_MULT_MAX
        if not ok_mult:
            errors.append(
                DslValidationIssue(
                    f"{path}.multiplier",
                    "INVALID_ATR_MULTIPLIER",
                    f"multiplier must be a finite number in [{ATR_MULT_MIN}, {ATR_MULT_MAX}]",
                )
            )
        if not ok_id or not ok_mult:
            return None
        assert ind is not None and mult is not None
        return AtrAdjustment(atr_indicator_id=ind.id, multiplier=mult)


def parse_strategy_definition(raw_definition: dict[str, Any]) -> StrategyDefinition:
    """Validate and parse a raw JSON dict into a typed ``StrategyDefinition``."""
    res = StrategyAstValidator().validate_or_raise(raw_definition)
    assert res.definition is not None
    return res.definition
