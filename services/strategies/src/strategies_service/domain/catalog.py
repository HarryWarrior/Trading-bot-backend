"""Curated deterministic strategies, parameter validation, and causal signal evaluation."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from strategies_service.domain.errors import InvalidStrategyParams, UnknownTemplate
from strategies_service.domain.models import (
    Bar,
    CausalMarketView,
    CausalSignal,
    OpenPositionView,
    OrderAction,
    OrderIntent,
    Side,
    StrategyTemplate,
)

_PRICE_Q = Decimal("0.00001")

STRATEGY_CATALOG: tuple[StrategyTemplate, ...] = (
    StrategyTemplate(
        key="ema_atr_trend",
        name="EMA Crossover + ATR Risk",
        description=(
            "Closed-bar fast/slow EMA crossover with ATR-based stop-loss and take-profit "
            "and hedging-safe position closes."
        ),
        default_params={
            "fast_period": 20,
            "slow_period": 50,
            "atr_period": 14,
            "sl_atr_mult": 1.5,
            "tp_atr_mult": 2.5,
            "volume_lots": 0.10,
            "point": 0.00001,
        },
        param_schema={
            "fast_period": {"type": "int", "min": 2, "max": 100},
            "slow_period": {"type": "int", "min": 5, "max": 300},
            "atr_period": {"type": "int", "min": 2, "max": 100},
            "sl_atr_mult": {"type": "float", "min": 0.5, "max": 10.0},
            "tp_atr_mult": {"type": "float", "min": 0.5, "max": 20.0},
            "volume_lots": {"type": "float", "min": 0.01, "max": 50.0},
            "point": {"type": "float", "min": 0.000001, "max": 1.0},
        },
        supported_timeframes=("M5", "M15", "M30", "H1", "H4", "D1"),
    ),
    StrategyTemplate(
        key="rsi_mean_reversion",
        name="RSI Mean Reversion + ATR Risk",
        description=(
            "Closed-bar Wilder RSI recovery from oversold/overbought extremes with ATR brackets."
        ),
        default_params={
            "rsi_period": 14,
            "oversold": 30.0,
            "overbought": 70.0,
            "atr_period": 14,
            "sl_atr_mult": 1.5,
            "tp_atr_mult": 2.0,
            "volume_lots": 0.10,
            "point": 0.00001,
        },
        param_schema={
            "rsi_period": {"type": "int", "min": 2, "max": 50},
            "oversold": {"type": "float", "min": 5.0, "max": 45.0},
            "overbought": {"type": "float", "min": 55.0, "max": 95.0},
            "atr_period": {"type": "int", "min": 2, "max": 100},
            "sl_atr_mult": {"type": "float", "min": 0.5, "max": 10.0},
            "tp_atr_mult": {"type": "float", "min": 0.5, "max": 20.0},
            "volume_lots": {"type": "float", "min": 0.01, "max": 50.0},
            "point": {"type": "float", "min": 0.000001, "max": 1.0},
        },
        supported_timeframes=("M5", "M15", "M30", "H1", "H4"),
    ),
)

_BY_KEY = {tpl.key: tpl for tpl in STRATEGY_CATALOG}


def get_template(template_key: str) -> StrategyTemplate:
    template = _BY_KEY.get(template_key)
    if template is None:
        raise UnknownTemplate(f"Unknown strategy template {template_key!r}")
    return template


def validate_template_params(template_key: str, raw_params: dict[str, Any]) -> dict[str, Any]:
    template = get_template(template_key)
    unknown = set(raw_params) - set(template.param_schema)
    if unknown:
        raise InvalidStrategyParams(f"Unsupported parameters: {', '.join(sorted(unknown))}")

    merged = dict(template.default_params)
    merged.update(raw_params)
    clean: dict[str, Any] = {}
    for key, spec in template.param_schema.items():
        val = merged[key]
        if isinstance(val, bool):
            raise InvalidStrategyParams(f"{key} cannot be a boolean")
        if spec["type"] == "int":
            if not isinstance(val, int):
                raise InvalidStrategyParams(f"{key} must be an integer")
            parsed: int | float = val
        else:
            if not isinstance(val, int | float):
                raise InvalidStrategyParams(f"{key} must be numeric")
            parsed = float(val)
        if parsed < spec["min"] or parsed > spec["max"]:
            raise InvalidStrategyParams(f"{key} must be between {spec['min']} and {spec['max']}")
        clean[key] = parsed

    if template_key == "ema_atr_trend" and clean["slow_period"] <= clean["fast_period"]:
        raise InvalidStrategyParams("slow_period must be strictly greater than fast_period")
    if template_key == "rsi_mean_reversion" and clean["overbought"] <= clean["oversold"] + 10.0:
        raise InvalidStrategyParams("overbought must exceed oversold by more than 10")
    return clean


def _ema_series(closes: list[float], period: int) -> list[float]:
    alpha = 2.0 / (period + 1)
    out = [closes[0]]
    for value in closes[1:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def _atr_series(bars: list[Bar], period: int) -> list[float]:
    trs = [float(bars[0].high - bars[0].low)]
    for i in range(1, len(bars)):
        high = float(bars[i].high)
        low = float(bars[i].low)
        prev_close = float(bars[i - 1].close)
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    atrs: list[float] = []
    window_sum = 0.0
    for i, tr in enumerate(trs):
        window_sum += tr
        if i >= period:
            window_sum -= trs[i - period]
        denom = min(i + 1, period)
        atrs.append(window_sum / denom)
    return atrs


def _wilder_rsi_series(closes: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gain = max(diff, 0.0)
        loss = max(-diff, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _quantize_dist(value: float, point: float) -> Decimal:
    p = Decimal(str(point))
    raw = Decimal(f"{value:.8f}")
    ticks = max(Decimal("1"), (raw / p).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return (ticks * p).quantize(_PRICE_Q)


def compute_causal_signals(
    template_key: str, params: dict[str, Any], bars: list[Bar]
) -> list[CausalSignal]:
    """Compute one causal signal per bar; index ``i`` only uses ``bars[:i+1]``."""
    clean = validate_template_params(template_key, params)
    if not bars:
        return []

    closes = [float(b.close) for b in bars]
    atrs = _atr_series(bars, clean["atr_period"])
    lots = Decimal(str(clean["volume_lots"])).quantize(Decimal("0.01"))
    point = float(clean["point"])

    if template_key == "ema_atr_trend":
        fast = _ema_series(closes, clean["fast_period"])
        slow = _ema_series(closes, clean["slow_period"])
        warmup = clean["slow_period"] + 1
        signals: list[CausalSignal] = []
        for i, bar in enumerate(bars):
            sl_dist = _quantize_dist(atrs[i] * clean["sl_atr_mult"], point)
            tp_dist = _quantize_dist(atrs[i] * clean["tp_atr_mult"], point)
            desired: Side | None = None
            reason = ""
            if i >= warmup:
                prev_diff = fast[i - 1] - slow[i - 1]
                curr_diff = fast[i] - slow[i]
                if prev_diff <= 0 < curr_diff:
                    desired = Side.BUY
                    reason = "ema_bullish_crossover"
                elif prev_diff >= 0 > curr_diff:
                    desired = Side.SELL
                    reason = "ema_bearish_crossover"
            signals.append(
                CausalSignal(
                    bar_index=i,
                    time=bar.time,
                    desired_side=desired,
                    volume_lots=lots,
                    sl_distance=sl_dist if desired else None,
                    tp_distance=tp_dist if desired else None,
                    reason=reason,
                    context={
                        "ema_fast": f"{fast[i]:.5f}",
                        "ema_slow": f"{slow[i]:.5f}",
                        "atr": f"{atrs[i]:.5f}",
                    },
                )
            )
        return signals

    # rsi_mean_reversion
    rsi = _wilder_rsi_series(closes, clean["rsi_period"])
    oversold = float(clean["oversold"])
    overbought = float(clean["overbought"])
    signals = []
    for i, bar in enumerate(bars):
        sl_dist = _quantize_dist(atrs[i] * clean["sl_atr_mult"], point)
        tp_dist = _quantize_dist(atrs[i] * clean["tp_atr_mult"], point)
        desired = None
        reason = ""
        if i >= 1 and rsi[i - 1] is not None and rsi[i] is not None:
            prev_r = rsi[i - 1]
            curr_r = rsi[i]
            assert prev_r is not None and curr_r is not None
            if prev_r <= oversold < curr_r:
                desired = Side.BUY
                reason = "rsi_oversold_recovery"
            elif prev_r >= overbought > curr_r:
                desired = Side.SELL
                reason = "rsi_overbought_reversal"
        signals.append(
            CausalSignal(
                bar_index=i,
                time=bar.time,
                desired_side=desired,
                volume_lots=lots,
                sl_distance=sl_dist if desired else None,
                tp_distance=tp_dist if desired else None,
                reason=reason,
                context={
                    "rsi": "" if rsi[i] is None else f"{rsi[i]:.2f}",
                    "atr": f"{atrs[i]:.5f}",
                },
            )
        )
    return signals


def signal_to_intents(
    signal: CausalSignal,
    symbol: str,
    close_price: Decimal,
    open_positions: list[OpenPositionView],
) -> list[OrderIntent]:
    """Translate a causal bar signal into hedging-safe close + open OrderIntents."""
    if signal.desired_side is None:
        return []

    intents: list[OrderIntent] = []
    opposite = Side.SELL if signal.desired_side == Side.BUY else Side.BUY
    ts_tag = int(signal.time.timestamp())
    seq = 0

    for pos in open_positions:
        if pos.symbol == symbol and pos.side == opposite:
            seq += 1
            intents.append(
                OrderIntent(
                    intent_id=f"{symbol}-{ts_tag}-close-{pos.ticket}-{seq}",
                    symbol=symbol,
                    action=OrderAction.CLOSE_POSITION,
                    side=signal.desired_side,
                    volume_lots=pos.volume_lots,
                    position_ticket=pos.ticket,
                    reduce_only=True,
                    reason=f"{signal.reason}_close_{opposite.value.lower()}",
                    context=signal.context,
                )
            )

    if not any(p.symbol == symbol and p.side == signal.desired_side for p in open_positions):
        sl_price = None
        tp_price = None
        if signal.sl_distance is not None:
            sl_price = (
                close_price - signal.sl_distance
                if signal.desired_side == Side.BUY
                else close_price + signal.sl_distance
            )
        if signal.tp_distance is not None:
            tp_price = (
                close_price + signal.tp_distance
                if signal.desired_side == Side.BUY
                else close_price - signal.tp_distance
            )
        seq += 1
        intents.append(
            OrderIntent(
                intent_id=f"{symbol}-{ts_tag}-open-{signal.desired_side.value.lower()}-{seq}",
                symbol=symbol,
                action=OrderAction.OPEN_MARKET,
                side=signal.desired_side,
                volume_lots=signal.volume_lots,
                sl=sl_price,
                tp=tp_price,
                reduce_only=False,
                reason=signal.reason,
                context=signal.context,
            )
        )
    return intents


def evaluate_template(
    template_key: str,
    params: dict[str, Any],
    symbol: str,
    view: CausalMarketView,
    open_positions: list[OpenPositionView],
) -> list[OrderIntent]:
    """Evaluate a template on the latest visible bar of ``CausalMarketView``."""
    visible_bars = view.bars()
    signals = compute_causal_signals(template_key, params, visible_bars)
    latest = signals[-1]
    return signal_to_intents(latest, symbol, view.current.close, open_positions)
