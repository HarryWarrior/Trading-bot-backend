"""Curated deterministic strategies, parameter validation, and causal signal evaluation."""

from __future__ import annotations

from datetime import UTC, date, timedelta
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
        market_regime="trend",
        recommended_risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 2.0,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": None,
            "be_offset_pips": 0.0,
            "trail_mode": "atr",
            "trail_atr_mult": 1.5,
            "trail_r_mult": None,
        },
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
        market_regime="range",
        recommended_risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "sl_pips": None,
            "tp_mode": "rr_multiple",
            "target_rr": 1.5,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": None,
            "be_offset_pips": 0.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
    ),
    StrategyTemplate(
        key="london_ny_breakout_rr",
        name="London / NY Session Box Breakout (2.5R)",
        description=(
            "Causal Asian/pre-London range box breakout during London/NY UTC hours "
            "with capped pip stop-loss and 2.5R target."
        ),
        default_params={
            "box_start_utc": 0,
            "box_end_utc": 7,
            "trade_start_utc": 7,
            "trade_end_utc": 16,
            "sl_pips_cap": 20.0,
            "target_rr": 2.5,
            "volume_lots": 0.10,
            "point": 0.00001,
        },
        param_schema={
            "box_start_utc": {"type": "int", "min": 0, "max": 23},
            "box_end_utc": {"type": "int", "min": 0, "max": 23},
            "trade_start_utc": {"type": "int", "min": 0, "max": 23},
            "trade_end_utc": {"type": "int", "min": 0, "max": 23},
            "sl_pips_cap": {"type": "float", "min": 2.0, "max": 200.0},
            "target_rr": {"type": "float", "min": 0.5, "max": 10.0},
            "volume_lots": {"type": "float", "min": 0.01, "max": 50.0},
            "point": {"type": "float", "min": 0.000001, "max": 1.0},
        },
        supported_timeframes=("M5", "M15", "M30", "H1"),
        market_regime="session_breakout",
        recommended_risk_config={
            "sl_mode": "pips",
            "sl_atr_mult": None,
            "sl_pips": 20.0,
            "tp_mode": "rr_multiple",
            "target_rr": 2.5,
            "tp_atr_mult": None,
            "tp_pips": None,
            "sizing_mode": "risk_pct_equity",
            "fixed_lots": None,
            "risk_pct": 1.0,
            "risk_usd": None,
            "be_trigger_r": 1.0,
            "be_offset_pips": 1.0,
            "trail_mode": "none",
            "trail_atr_mult": None,
            "trail_r_mult": None,
        },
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
    if template_key == "london_ny_breakout_rr":
        if clean["box_start_utc"] == clean["box_end_utc"]:
            raise InvalidStrategyParams("box_start_utc and box_end_utc must differ")
        if clean["trade_start_utc"] == clean["trade_end_utc"]:
            raise InvalidStrategyParams("trade_start_utc and trade_end_utc must differ")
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


def _in_hour_window(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    if start_hour > end_hour:
        return hour >= start_hour or hour < end_hour
    return True


def _compute_london_ny_breakout_signals(
    clean: dict[str, Any], bars: list[Bar], lots: Decimal, point: float
) -> list[CausalSignal]:
    box_start = int(clean["box_start_utc"])
    box_end = int(clean["box_end_utc"])
    trade_start = int(clean["trade_start_utc"])
    trade_end = int(clean["trade_end_utc"])
    sl_pips_cap = float(clean["sl_pips_cap"])
    target_rr = float(clean["target_rr"])
    p_dec = Decimal(str(point))
    pip_dec = p_dec * Decimal("10") if p_dec in (Decimal("0.00001"), Decimal("0.001")) else p_dec
    pip_float = float(pip_dec)

    current_session_day: date | None = None
    box_high: Decimal | None = None
    box_low: Decimal | None = None
    box_bars = 0
    traded_sides: set[Side] = set()
    signals: list[CausalSignal] = []

    for i, bar in enumerate(bars):
        utc_dt = bar.time.astimezone(UTC)
        hour = utc_dt.hour
        session_day = utc_dt.date()
        if box_start > box_end and hour >= box_start:
            session_day = session_day + timedelta(days=1)

        if session_day != current_session_day:
            current_session_day = session_day
            box_high = None
            box_low = None
            box_bars = 0
            traded_sides = set()

        desired: Side | None = None
        reason = ""
        sl_dist: Decimal | None = None
        tp_dist: Decimal | None = None

        if _in_hour_window(hour, box_start, box_end):
            box_high = bar.high if box_high is None else max(box_high, bar.high)
            box_low = bar.low if box_low is None else min(box_low, bar.low)
            box_bars += 1
        elif (
            _in_hour_window(hour, trade_start, trade_end)
            and box_high is not None
            and box_low is not None
            and box_bars >= 1
        ):
            if bar.close > box_high and Side.BUY not in traded_sides:
                desired = Side.BUY
                reason = "london_ny_bullish_breakout"
                traded_sides.add(Side.BUY)
                raw_box_sl = float(bar.close - box_low)
            elif bar.close < box_low and Side.SELL not in traded_sides:
                desired = Side.SELL
                reason = "london_ny_bearish_breakout"
                traded_sides.add(Side.SELL)
                raw_box_sl = float(box_high - bar.close)
            else:
                raw_box_sl = 0.0

            if desired is not None:
                bounded_sl = min(max(raw_box_sl, pip_float), sl_pips_cap * pip_float)
                sl_dist = _quantize_dist(bounded_sl, point)
                tp_dist = _quantize_dist(float(sl_dist) * target_rr, point)

        signals.append(
            CausalSignal(
                bar_index=i,
                time=bar.time,
                desired_side=desired,
                volume_lots=lots,
                sl_distance=sl_dist,
                tp_distance=tp_dist,
                reason=reason,
                context={
                    "box_high": "" if box_high is None else f"{box_high:.5f}",
                    "box_low": "" if box_low is None else f"{box_low:.5f}",
                    "hour_utc": str(hour),
                },
            )
        )
    return signals


def compute_causal_signals(
    template_key: str, params: dict[str, Any], bars: list[Bar]
) -> list[CausalSignal]:
    """Compute one causal signal per bar; index ``i`` only uses ``bars[:i+1]``."""
    clean = validate_template_params(template_key, params)
    if not bars:
        return []

    lots = Decimal(str(clean["volume_lots"])).quantize(Decimal("0.01"))
    point = float(clean["point"])

    if template_key == "london_ny_breakout_rr":
        return _compute_london_ny_breakout_signals(clean, bars, lots, point)

    closes = [float(b.close) for b in bars]
    atrs = _atr_series(bars, clean["atr_period"])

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
    intents: list[OrderIntent] = []
    ts_tag = int(signal.time.timestamp())
    seq = 0
    closed_tickets: set[int] = set()

    def add_close(pos: OpenPositionView, reason: str) -> None:
        nonlocal seq
        if pos.ticket in closed_tickets:
            return
        closed_tickets.add(pos.ticket)
        seq += 1
        close_side = Side.SELL if pos.side == Side.BUY else Side.BUY
        intents.append(
            OrderIntent(
                intent_id=f"{symbol}-{ts_tag}-close-{pos.ticket}-{seq}",
                symbol=symbol,
                action=OrderAction.CLOSE_POSITION,
                side=close_side,
                volume_lots=pos.volume_lots,
                position_ticket=pos.ticket,
                reduce_only=True,
                reason=reason,
                context=signal.context,
            )
        )

    exit_long = signal.exit_long or signal.context.get("exit_long") == "true"
    exit_short = signal.exit_short or signal.context.get("exit_short") == "true"

    if exit_long:
        for pos in open_positions:
            if pos.symbol == symbol and pos.side == Side.BUY:
                add_close(pos, f"{signal.reason or 'dsl_exit'}_close_buy")

    if exit_short:
        for pos in open_positions:
            if pos.symbol == symbol and pos.side == Side.SELL:
                add_close(pos, f"{signal.reason or 'dsl_exit'}_close_sell")

    if signal.desired_side is None:
        return intents

    opposite = Side.SELL if signal.desired_side == Side.BUY else Side.BUY
    for pos in open_positions:
        if pos.symbol == symbol and pos.side == opposite:
            add_close(pos, f"{signal.reason}_close_{opposite.value.lower()}")

    remaining_same_side = any(
        p.symbol == symbol and p.side == signal.desired_side and p.ticket not in closed_tickets
        for p in open_positions
    )
    if not remaining_same_side:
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
