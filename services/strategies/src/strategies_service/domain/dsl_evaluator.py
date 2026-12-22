"""Pure-Python causal DSL AST evaluator shared by strategies, backtester, and execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from strategies_service.domain.catalog import signal_to_intents
from strategies_service.domain.dsl import (
    AndNode,
    BetweenNode,
    ConditionNode,
    ConstantOperand,
    CrossesAboveNode,
    CrossesBelowNode,
    GtNode,
    InSessionUtcNode,
    LtNode,
    NotNode,
    Operand,
    OrNode,
    PriceFieldOperand,
    StrategyDefinition,
    compute_definition_warmup_bars,
)
from strategies_service.domain.indicators import compute_indicator_series
from strategies_service.domain.models import (
    Bar,
    CausalMarketView,
    CausalSignal,
    OpenPositionView,
    OrderIntent,
    Side,
)

_PRICE_Q = Decimal("0.00001")


@dataclass(frozen=True)
class DslEvaluationResult:
    signals: list[CausalSignal]
    warmup_bars: int
    conflicting_signal_count: int


def _price_field_value(bar: Bar, field: str) -> float:
    if field == "open":
        return float(bar.open)
    if field == "high":
        return float(bar.high)
    if field == "low":
        return float(bar.low)
    return float(bar.close)


def _in_utc_session(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    if start_hour > end_hour:
        return hour >= start_hour or hour < end_hour
    return True


def _quantize_dist(value: float, point: Decimal) -> Decimal:
    raw = Decimal(f"{value:.8f}")
    ticks = max(Decimal("1"), (raw / point).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return (ticks * point).quantize(_PRICE_Q)


def _resolve_sl_tp_for_signal(
    risk_config: dict[str, Any] | None,
    atr_val: float | None,
    symbol: str | None,
) -> tuple[Decimal, Decimal | None, Decimal | None]:
    lots = Decimal("0.10")
    if risk_config is None:
        return lots, None, None

    if risk_config.get("sizing_mode", "fixed_lots") == "fixed_lots" and risk_config.get(
        "fixed_lots"
    ):
        lots = Decimal(str(risk_config["fixed_lots"])).quantize(Decimal("0.01"))

    upper = (symbol or "EURUSD").upper()
    if "XAU" in upper or "GOLD" in upper:
        point = Decimal("0.01")
        pip = Decimal("0.01")
    elif "JPY" in upper:
        point = Decimal("0.001")
        pip = Decimal("0.01")
    else:
        point = Decimal("0.00001")
        pip = Decimal("0.0001")

    sl_dist: Decimal | None = None
    sl_mode = risk_config.get("sl_mode", "atr_multiple")
    if sl_mode == "pips" and risk_config.get("sl_pips") is not None:
        sl_dist = (Decimal(str(risk_config["sl_pips"])) * pip).quantize(_PRICE_Q)
    elif sl_mode == "atr_multiple" and risk_config.get("sl_atr_mult") is not None:
        if atr_val is not None and atr_val > 0.0:
            sl_dist = _quantize_dist(atr_val * float(risk_config["sl_atr_mult"]), point)

    tp_dist: Decimal | None = None
    tp_mode = risk_config.get("tp_mode", "rr_multiple")
    if (
        tp_mode == "rr_multiple"
        and risk_config.get("target_rr") is not None
        and sl_dist is not None
    ):
        tp_dist = (sl_dist * Decimal(str(risk_config["target_rr"]))).quantize(_PRICE_Q)
    elif tp_mode == "atr_multiple" and risk_config.get("tp_atr_mult") is not None:
        if atr_val is not None and atr_val > 0.0:
            tp_dist = _quantize_dist(atr_val * float(risk_config["tp_atr_mult"]), point)
    elif tp_mode == "pips" and risk_config.get("tp_pips") is not None:
        tp_dist = (Decimal(str(risk_config["tp_pips"])) * pip).quantize(_PRICE_Q)

    return lots, sl_dist, tp_dist


class CausalDslEvaluator:
    """Evaluates ``StrategyDefinition`` causally over closed OHLCV bars."""

    def evaluate_series(
        self,
        definition: StrategyDefinition,
        bars: list[Bar],
        *,
        risk_config: dict[str, Any] | None = None,
        symbol: str | None = None,
    ) -> DslEvaluationResult:
        warmup = compute_definition_warmup_bars(definition)
        if not bars:
            return DslEvaluationResult(signals=[], warmup_bars=warmup, conflicting_signal_count=0)

        series_by_id: dict[str, dict[str, list[float | None]]] = {
            ind.id: compute_indicator_series(ind, bars, definition.base_timeframe)
            for ind in definition.indicators
        }
        atr_ids = [ind.id for ind in definition.indicators if ind.type == "ATR"]
        primary_atr_series = series_by_id[atr_ids[0]]["value"] if atr_ids else None

        def eval_operand(op: Operand, bar_idx: int, extra_offset: int = 0) -> float | None:
            if isinstance(op, ConstantOperand):
                base_val = float(op.value)
                adj_idx = bar_idx - extra_offset
            elif isinstance(op, PriceFieldOperand):
                idx = bar_idx - op.offset - extra_offset
                if idx < 0:
                    return None
                base_val = _price_field_value(bars[idx], op.field)
                adj_idx = idx
            else:
                idx = bar_idx - op.offset - extra_offset
                if idx < 0:
                    return None
                raw_v = series_by_id[op.indicator_id][op.output][idx]
                if raw_v is None:
                    return None
                base_val = raw_v
                adj_idx = idx

            if op.atr_adjustment is not None:
                if adj_idx < 0:
                    return None
                atr_v = series_by_id[op.atr_adjustment.atr_indicator_id]["value"][adj_idx]
                if atr_v is None:
                    return None
                base_val = base_val + float(op.atr_adjustment.multiplier) * atr_v
            return base_val

        def eval_node(node: ConditionNode, bar_idx: int) -> bool:
            if isinstance(node, AndNode):
                return all(eval_node(c, bar_idx) for c in node.children)
            if isinstance(node, OrNode):
                return any(eval_node(c, bar_idx) for c in node.children)
            if isinstance(node, NotNode):
                return not eval_node(node.child, bar_idx)
            if isinstance(node, GtNode):
                lv = eval_operand(node.left, bar_idx)
                rv = eval_operand(node.right, bar_idx)
                return lv is not None and rv is not None and lv > rv
            if isinstance(node, LtNode):
                lv = eval_operand(node.left, bar_idx)
                rv = eval_operand(node.right, bar_idx)
                return lv is not None and rv is not None and lv < rv
            if isinstance(node, CrossesAboveNode):
                l_prev = eval_operand(node.left, bar_idx, extra_offset=1)
                r_prev = eval_operand(node.right, bar_idx, extra_offset=1)
                l_curr = eval_operand(node.left, bar_idx, extra_offset=0)
                r_curr = eval_operand(node.right, bar_idx, extra_offset=0)
                if l_prev is None or r_prev is None or l_curr is None or r_curr is None:
                    return False
                return l_prev <= r_prev and l_curr > r_curr
            if isinstance(node, CrossesBelowNode):
                l_prev = eval_operand(node.left, bar_idx, extra_offset=1)
                r_prev = eval_operand(node.right, bar_idx, extra_offset=1)
                l_curr = eval_operand(node.left, bar_idx, extra_offset=0)
                r_curr = eval_operand(node.right, bar_idx, extra_offset=0)
                if l_prev is None or r_prev is None or l_curr is None or r_curr is None:
                    return False
                return l_prev >= r_prev and l_curr < r_curr
            if isinstance(node, BetweenNode):
                tv = eval_operand(node.target, bar_idx)
                lo = eval_operand(node.min, bar_idx)
                hi = eval_operand(node.max, bar_idx)
                return tv is not None and lo is not None and hi is not None and lo <= tv <= hi
            if isinstance(node, InSessionUtcNode):
                hr = bars[bar_idx].time.astimezone(UTC).hour
                return _in_utc_session(hr, node.start_hour_utc, node.end_hour_utc)
            # PRICE_RELATION
            p_idx = bar_idx - node.price_offset
            if p_idx < 0:
                return False
            pv = _price_field_value(bars[p_idx], node.price_field)
            tv = eval_operand(node.target, bar_idx)
            if tv is None:
                return False
            if node.comparator == "GT":
                return pv > tv
            if node.comparator == "LT":
                return pv < tv
            if node.comparator == "GTE":
                return pv >= tv
            return pv <= tv

        signals: list[CausalSignal] = []
        conflicts = 0
        rules = definition.rules

        for i, bar in enumerate(bars):
            atr_val = primary_atr_series[i] if primary_atr_series is not None else None
            lots, sl_dist, tp_dist = _resolve_sl_tp_for_signal(risk_config, atr_val, symbol)
            ctx: dict[str, str] = {}
            if atr_val is not None:
                ctx["atr"] = f"{atr_val:.5f}"

            if (i + 1) < warmup:
                signals.append(
                    CausalSignal(
                        bar_index=i,
                        time=bar.time,
                        desired_side=None,
                        volume_lots=lots,
                        sl_distance=None,
                        tp_distance=None,
                        reason="",
                        context=ctx,
                        exit_long=False,
                        exit_short=False,
                    )
                )
                continue

            long_exit_fired = rules.long_exit is not None and eval_node(rules.long_exit, i)
            short_exit_fired = rules.short_exit is not None and eval_node(rules.short_exit, i)
            long_entry_raw = rules.long_entry is not None and eval_node(rules.long_entry, i)
            short_entry_raw = rules.short_entry is not None and eval_node(rules.short_entry, i)

            # Same-bar exit-before-entry precedence
            long_entry_fired = long_entry_raw and not long_exit_fired
            short_entry_fired = short_entry_raw and not short_exit_fired

            if long_exit_fired:
                ctx["exit_long"] = "true"
            if short_exit_fired:
                ctx["exit_short"] = "true"

            desired: Side | None = None
            reason = ""
            if long_entry_fired and short_entry_fired:
                conflicts += 1
                ctx["conflict"] = "skip"
                reason = "conflicting_entry_skipped"
            elif long_entry_fired:
                desired = Side.BUY
                reason = "dsl_long_entry"
            elif short_entry_fired:
                desired = Side.SELL
                reason = "dsl_short_entry"
            elif long_exit_fired or short_exit_fired:
                reason = "dsl_exit"

            signals.append(
                CausalSignal(
                    bar_index=i,
                    time=bar.time,
                    desired_side=desired,
                    volume_lots=lots,
                    sl_distance=sl_dist if desired is not None else None,
                    tp_distance=tp_dist if desired is not None else None,
                    reason=reason,
                    context=ctx,
                    exit_long=long_exit_fired,
                    exit_short=short_exit_fired,
                )
            )

        return DslEvaluationResult(
            signals=signals,
            warmup_bars=warmup,
            conflicting_signal_count=conflicts,
        )

    def signals_for_series(
        self,
        definition: StrategyDefinition,
        bars: list[Bar],
        *,
        risk_config: dict[str, Any] | None = None,
        symbol: str | None = None,
    ) -> list[CausalSignal]:
        return self.evaluate_series(
            definition, bars, risk_config=risk_config, symbol=symbol
        ).signals

    def on_bar(
        self,
        definition: StrategyDefinition,
        symbol: str,
        view: CausalMarketView,
        open_positions: list[OpenPositionView],
        *,
        risk_config: dict[str, Any] | None = None,
    ) -> list[OrderIntent]:
        visible_bars = view.bars()
        signals = self.signals_for_series(
            definition, visible_bars, risk_config=risk_config, symbol=symbol
        )
        if not signals:
            return []
        return signal_to_intents(signals[-1], symbol, view.current.close, open_positions)
