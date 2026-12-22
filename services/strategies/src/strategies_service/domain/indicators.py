"""Clean-room, zero-lookahead pure-Python causal indicators for Spec 014."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

from strategies_service.domain.dsl import TIMEFRAME_MINUTES, IndicatorSpec
from strategies_service.domain.errors import InvalidDslDefinition
from strategies_service.domain.models import Bar


def _bar_source(bar: Bar, source: str) -> float:
    if source == "open":
        return float(bar.open)
    if source == "high":
        return float(bar.high)
    if source == "low":
        return float(bar.low)
    if source == "hlc3":
        return float(bar.high + bar.low + bar.close) / 3.0
    return float(bar.close)


def _sma_series(values: list[float], period: int) -> list[float | None]:
    n = len(values)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    window_sum = sum(values[:period])
    out[period - 1] = window_sum / period
    for i in range(period, n):
        window_sum += values[i] - values[i - period]
        out[i] = window_sum / period
    return out


def _sma_seeded_ema(values: list[float], period: int) -> list[float | None]:
    n = len(values)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    alpha = 2.0 / (period + 1)
    prev = seed
    for i in range(period, n):
        curr = alpha * values[i] + (1.0 - alpha) * prev
        out[i] = curr
        prev = curr
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    if avg_gain == 0.0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _wilder_rsi(values: list[float], period: int) -> list[float | None]:
    n = len(values)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gain_sum = 0.0
    loss_sum = 0.0
    for i in range(1, period + 1):
        diff = values[i] - values[i - 1]
        if diff > 0.0:
            gain_sum += diff
        elif diff < 0.0:
            loss_sum += -diff
    avg_gain = gain_sum / period
    avg_loss = loss_sum / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period + 1, n):
        diff = values[i] - values[i - 1]
        gain = diff if diff > 0.0 else 0.0
        loss = -diff if diff < 0.0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _wilder_atr(bars: list[Bar], period: int) -> list[float | None]:
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    trs = [float(bars[0].high - bars[0].low)]
    for i in range(1, n):
        hi = float(bars[i].high)
        lo = float(bars[i].low)
        prev_c = float(bars[i - 1].close)
        trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
    rma = sum(trs[:period]) / period
    out[period - 1] = rma
    for i in range(period, n):
        rma = (rma * (period - 1) + trs[i]) / period
        out[i] = rma
    return out


def _wilder_adx(bars: list[Bar], period: int) -> dict[str, list[float | None]]:
    n = len(bars)
    adx_out: list[float | None] = [None] * n
    plus_out: list[float | None] = [None] * n
    minus_out: list[float | None] = [None] * n
    if n <= period:
        return {"adx": adx_out, "plus_di": plus_out, "minus_di": minus_out}

    trs = [0.0] * n
    plus_dms = [0.0] * n
    minus_dms = [0.0] * n
    for i in range(1, n):
        hi = float(bars[i].high)
        lo = float(bars[i].low)
        prev_hi = float(bars[i - 1].high)
        prev_lo = float(bars[i - 1].low)
        prev_c = float(bars[i - 1].close)
        trs[i] = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        up_move = hi - prev_hi
        down_move = prev_lo - lo
        plus_dms[i] = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dms[i] = down_move if (down_move > up_move and down_move > 0.0) else 0.0

    sm_tr = sum(trs[1 : period + 1]) / period
    sm_plus = sum(plus_dms[1 : period + 1]) / period
    sm_minus = sum(minus_dms[1 : period + 1]) / period

    dx_series: list[float | None] = [None] * n
    for i in range(period, n):
        if i > period:
            sm_tr = (sm_tr * (period - 1) + trs[i]) / period
            sm_plus = (sm_plus * (period - 1) + plus_dms[i]) / period
            sm_minus = (sm_minus * (period - 1) + minus_dms[i]) / period
        p_di = (100.0 * sm_plus / sm_tr) if sm_tr > 0.0 else 0.0
        m_di = (100.0 * sm_minus / sm_tr) if sm_tr > 0.0 else 0.0
        plus_out[i] = p_di
        minus_out[i] = m_di
        di_sum = p_di + m_di
        dx_series[i] = (100.0 * abs(p_di - m_di) / di_sum) if di_sum > 0.0 else 0.0

    adx_seed_idx = 2 * period - 1
    if n > adx_seed_idx:
        seed_vals = [dx_series[j] for j in range(period, adx_seed_idx + 1)]
        assert all(v is not None for v in seed_vals)
        adx_val = sum(v for v in seed_vals if v is not None) / period
        adx_out[adx_seed_idx] = adx_val
        for i in range(adx_seed_idx + 1, n):
            dx_i = dx_series[i]
            assert dx_i is not None
            adx_val = (adx_val * (period - 1) + dx_i) / period
            adx_out[i] = adx_val

    return {"adx": adx_out, "plus_di": plus_out, "minus_di": minus_out}


def _bollinger_bands(
    values: list[float], period: int, std_dev: float
) -> dict[str, list[float | None]]:
    n = len(values)
    upper: list[float | None] = [None] * n
    middle: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    bandwidth: list[float | None] = [None] * n
    if n < period:
        return {"upper": upper, "middle": middle, "lower": lower, "bandwidth": bandwidth}

    for i in range(period - 1, n):
        window = values[i - period + 1 : i + 1]
        mid = sum(window) / period
        var = sum((v - mid) ** 2 for v in window) / period
        sd = math.sqrt(var)
        up = mid + std_dev * sd
        lo = mid - std_dev * sd
        bw = ((up - lo) / mid) if mid != 0.0 else 0.0
        upper[i] = up
        middle[i] = mid
        lower[i] = lo
        bandwidth[i] = bw
    return {"upper": upper, "middle": middle, "lower": lower, "bandwidth": bandwidth}


def _donchian_channel(bars: list[Bar], period: int) -> dict[str, list[float | None]]:
    n = len(bars)
    high_out: list[float | None] = [None] * n
    low_out: list[float | None] = [None] * n
    mid_out: list[float | None] = [None] * n
    if n < period:
        return {"high": high_out, "low": low_out, "middle": mid_out}
    for i in range(period - 1, n):
        window = bars[i - period + 1 : i + 1]
        hi = max(float(b.high) for b in window)
        lo = min(float(b.low) for b in window)
        high_out[i] = hi
        low_out[i] = lo
        mid_out[i] = (hi + lo) / 2.0
    return {"high": high_out, "low": low_out, "middle": mid_out}


def _macd(
    closes: list[float], fast_period: int, slow_period: int, signal_period: int
) -> dict[str, list[float | None]]:
    n = len(closes)
    fast_ema = _sma_seeded_ema(closes, fast_period)
    slow_ema = _sma_seeded_ema(closes, slow_period)
    line_out: list[float | None] = [None] * n
    sig_out: list[float | None] = [None] * n
    hist_out: list[float | None] = [None] * n

    defined_lines: list[float] = []
    start_idx = slow_period - 1
    for i in range(start_idx, n):
        f_val = fast_ema[i]
        s_val = slow_ema[i]
        if f_val is not None and s_val is not None:
            diff = f_val - s_val
            line_out[i] = diff
            defined_lines.append(diff)

    sig_vals = _sma_seeded_ema(defined_lines, signal_period)
    for offset, sig in enumerate(sig_vals):
        idx = start_idx + offset
        if sig is not None:
            line_v = line_out[idx]
            assert line_v is not None
            sig_out[idx] = sig
            hist_out[idx] = line_v - sig

    return {"line": line_out, "signal": sig_out, "hist": hist_out}


def _in_hour_window(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    if start_hour > end_hour:
        return hour >= start_hour or hour < end_hour
    return True


def _session_range_box(
    bars: list[Bar], base_timeframe: str, start_hour: int, end_hour: int
) -> dict[str, list[float | None]]:
    n = len(bars)
    high_out: list[float | None] = [None] * n
    low_out: list[float | None] = [None] * n
    mid_out: list[float | None] = [None] * n
    ready_out: list[float | None] = [0.0] * n
    if n == 0:
        return {"high": high_out, "low": low_out, "midpoint": mid_out, "is_ready": ready_out}

    base_delta = timedelta(minutes=TIMEFRAME_MINUTES[base_timeframe])
    active_day: date | None = None
    active_high: float | None = None
    active_low: float | None = None
    active_bars = 0

    completed_day: date | None = None
    frozen_high: float | None = None
    frozen_low: float | None = None

    for i, bar in enumerate(bars):
        open_utc = bar.time.astimezone(UTC)
        close_utc = open_utc + base_delta
        hour = open_utc.hour

        if _in_hour_window(hour, start_hour, end_hour):
            sess_day = open_utc.date()
            if start_hour > end_hour and hour >= start_hour:
                sess_day = sess_day + timedelta(days=1)
            if sess_day != active_day:
                active_day = sess_day
                active_high = None
                active_low = None
                active_bars = 0
            hi = float(bar.high)
            lo = float(bar.low)
            active_high = hi if active_high is None else max(active_high, hi)
            active_low = lo if active_low is None else min(active_low, lo)
            active_bars += 1
            completed_day = sess_day
            frozen_high = active_high
            frozen_low = active_low
            ready_out[i] = 0.0
            continue

        if start_hour < end_hour:
            expected_day = (
                open_utc.date() if hour >= end_hour else (open_utc.date() - timedelta(days=1))
            )
        else:
            expected_day = open_utc.date()

        end_dt = datetime(
            expected_day.year, expected_day.month, expected_day.day, end_hour, 0, 0, tzinfo=UTC
        )
        if (
            completed_day == expected_day
            and active_day == expected_day
            and active_bars > 0
            and frozen_high is not None
            and frozen_low is not None
            and close_utc >= end_dt
        ):
            high_out[i] = frozen_high
            low_out[i] = frozen_low
            mid_out[i] = (frozen_high + frozen_low) / 2.0
            ready_out[i] = 1.0
        else:
            ready_out[i] = 0.0

    return {"high": high_out, "low": low_out, "midpoint": mid_out, "is_ready": ready_out}


def _higher_timeframe_ema(
    bars: list[Bar], base_timeframe: str, htf: str, period: int, source: str
) -> list[float | None]:
    n = len(bars)
    out: list[float | None] = [None] * n
    if n == 0:
        return out

    base_delta = timedelta(minutes=TIMEFRAME_MINUTES[base_timeframe])
    htf_seconds = TIMEFRAME_MINUTES[htf] * 60
    htf_delta = timedelta(seconds=htf_seconds)
    alpha = 2.0 / (period + 1)

    htf_closes: list[float] = []
    curr_ema: float | None = None

    open_bucket_start: datetime | None = None
    open_bucket_close: datetime | None = None
    open_bucket_val: float = 0.0

    def push_closed_htf(val: float) -> None:
        nonlocal curr_ema
        htf_closes.append(val)
        if len(htf_closes) == period:
            curr_ema = sum(htf_closes) / period
        elif len(htf_closes) > period and curr_ema is not None:
            curr_ema = alpha * val + (1.0 - alpha) * curr_ema

    for i, bar in enumerate(bars):
        open_utc = bar.time.astimezone(UTC)
        close_utc = open_utc + base_delta
        bucket_epoch = (int(open_utc.timestamp()) // htf_seconds) * htf_seconds
        bucket_start = datetime.fromtimestamp(bucket_epoch, tz=UTC)
        bucket_close = bucket_start + htf_delta
        val = _bar_source(bar, source)

        if open_bucket_start is not None and bucket_start != open_bucket_start:
            push_closed_htf(open_bucket_val)
            open_bucket_start = None
            open_bucket_close = None

        open_bucket_start = bucket_start
        open_bucket_close = bucket_close
        open_bucket_val = val

        if open_bucket_close <= close_utc:
            push_closed_htf(open_bucket_val)
            open_bucket_start = None
            open_bucket_close = None

        out[i] = curr_ema

    return out


def _swing_pivot_structure(
    bars: list[Bar], left_bars: int, right_lag: int
) -> dict[str, list[float | None]]:
    """Causal confirmed swing pivots, BOS, and CHoCH (pivots visible only after ``right_lag``)."""
    n = len(bars)
    swing_high_out: list[float | None] = [None] * n
    swing_low_out: list[float | None] = [None] * n
    trend_out: list[float | None] = [None] * n
    bos_out: list[float | None] = [None] * n
    choch_out: list[float | None] = [None] * n

    last_sh: float | None = None
    last_sl: float | None = None
    sh_broken = False
    sl_broken = False
    trend_state: float = 0.0

    for k in range(n):
        p = k - right_lag
        if p >= left_bars:
            cand_hi = float(bars[p].high)
            cand_lo = float(bars[p].low)
            left_his = [float(bars[j].high) for j in range(p - left_bars, p)]
            right_his = [float(bars[j].high) for j in range(p + 1, k + 1)]
            if cand_hi >= max(left_his) and cand_hi > max(right_his):
                last_sh = cand_hi
                sh_broken = False

            left_los = [float(bars[j].low) for j in range(p - left_bars, p)]
            right_los = [float(bars[j].low) for j in range(p + 1, k + 1)]
            if cand_lo <= min(left_los) and cand_lo < min(right_los):
                last_sl = cand_lo
                sl_broken = False

        close_k = float(bars[k].close)
        bos_val = 0.0
        choch_val = 0.0

        if last_sh is not None and not sh_broken and close_k > last_sh:
            if trend_state == -1.0:
                choch_val = 1.0
            else:
                bos_val = 1.0
            trend_state = 1.0
            sh_broken = True
        elif last_sl is not None and not sl_broken and close_k < last_sl:
            if trend_state == 1.0:
                choch_val = 1.0
            else:
                bos_val = 1.0
            trend_state = -1.0
            sl_broken = True

        swing_high_out[k] = last_sh
        swing_low_out[k] = last_sl
        trend_out[k] = trend_state if (last_sh is not None or last_sl is not None) else None
        bos_out[k] = bos_val
        choch_out[k] = choch_val

    return {
        "last_swing_high": swing_high_out,
        "last_swing_low": swing_low_out,
        "trend_state": trend_out,
        "bos_confirmed": bos_out,
        "choch_confirmed": choch_out,
    }


def _fair_value_gap(
    bars: list[Bar], min_body_atr: float, max_age_bars: int, atr_period: int
) -> dict[str, list[float | None]]:
    """Causal 3-candle FVG detector with persistent unmitigated zone and TTL expiration."""
    n = len(bars)
    bull_top_out: list[float | None] = [None] * n
    bull_mid_out: list[float | None] = [None] * n
    bull_bot_out: list[float | None] = [None] * n
    bull_act_out: list[float | None] = [None] * n
    bear_top_out: list[float | None] = [None] * n
    bear_mid_out: list[float | None] = [None] * n
    bear_bot_out: list[float | None] = [None] * n
    bear_act_out: list[float | None] = [None] * n

    atrs = _wilder_atr(bars, atr_period)
    bull_zone: tuple[float, float, float] | None = None
    bull_age = 0
    bear_zone: tuple[float, float, float] | None = None
    bear_age = 0

    for k in range(n):
        close_k = float(bars[k].close)
        if bull_zone is not None:
            bull_age += 1
            if bull_age > max_age_bars or close_k < bull_zone[2]:
                bull_zone = None
                bull_age = 0
        if bear_zone is not None:
            bear_age += 1
            if bear_age > max_age_bars or close_k > bear_zone[0]:
                bear_zone = None
                bear_age = 0

        if k >= 2:
            atr_mid = atrs[k - 1]
            body_mid = abs(float(bars[k - 1].close) - float(bars[k - 1].open))
            if atr_mid is not None and atr_mid > 0.0 and body_mid >= min_body_atr * atr_mid:
                hi_prev2 = float(bars[k - 2].high)
                lo_prev2 = float(bars[k - 2].low)
                lo_k = float(bars[k].low)
                hi_k = float(bars[k].high)
                if lo_k > hi_prev2:
                    bull_zone = (lo_k, (lo_k + hi_prev2) / 2.0, hi_prev2)
                    bull_age = 0
                elif hi_k < lo_prev2:
                    bear_zone = (lo_prev2, (lo_prev2 + hi_k) / 2.0, hi_k)
                    bear_age = 0

        if bull_zone is not None:
            bull_top_out[k], bull_mid_out[k], bull_bot_out[k] = bull_zone
            bull_act_out[k] = 1.0
        else:
            bull_act_out[k] = 0.0

        if bear_zone is not None:
            bear_top_out[k], bear_mid_out[k], bear_bot_out[k] = bear_zone
            bear_act_out[k] = 1.0
        else:
            bear_act_out[k] = 0.0

    return {
        "bull_top": bull_top_out,
        "bull_mid": bull_mid_out,
        "bull_bottom": bull_bot_out,
        "bull_active": bull_act_out,
        "bear_top": bear_top_out,
        "bear_mid": bear_mid_out,
        "bear_bottom": bear_bot_out,
        "bear_active": bear_act_out,
    }


def _session_vwap(bars: list[Bar], session_start_utc: int) -> dict[str, list[float | None]]:
    """Causal intraday session VWAP with 1-sigma bands and standardized Z-distance."""
    n = len(bars)
    vwap_out: list[float | None] = [None] * n
    upper_out: list[float | None] = [None] * n
    lower_out: list[float | None] = [None] * n
    z_out: list[float | None] = [None] * n

    current_epoch: date | None = None
    sum_pv = 0.0
    sum_v = 0.0
    sum_p2v = 0.0

    for k, bar in enumerate(bars):
        open_utc = bar.time.astimezone(UTC)
        epoch = (open_utc - timedelta(hours=session_start_utc)).date()
        if epoch != current_epoch:
            current_epoch = epoch
            sum_pv = 0.0
            sum_v = 0.0
            sum_p2v = 0.0

        tp = (float(bar.high) + float(bar.low) + float(bar.close)) / 3.0
        vol = float(bar.volume) if bar.volume > 0 else 1.0
        sum_pv += tp * vol
        sum_v += vol
        sum_p2v += tp * tp * vol

        vwap = sum_pv / sum_v
        var = max(0.0, (sum_p2v / sum_v) - (vwap * vwap))
        sd = math.sqrt(var)
        vwap_out[k] = vwap
        upper_out[k] = vwap + sd
        lower_out[k] = vwap - sd
        z_out[k] = (float(bar.close) - vwap) / sd if sd > 0.0 else 0.0

    return {
        "vwap": vwap_out,
        "upper_1sd": upper_out,
        "lower_1sd": lower_out,
        "z_distance": z_out,
    }


def _atr_percentile_regime(
    bars: list[Bar], atr_period: int, rank_window: int
) -> dict[str, list[float | None]]:
    """Causal rolling ATR percentile rank (0..100) and ratio to window mean."""
    n = len(bars)
    pct_out: list[float | None] = [None] * n
    ratio_out: list[float | None] = [None] * n
    atrs = _wilder_atr(bars, atr_period)
    valid_history: list[float] = []

    for k, val in enumerate(atrs):
        if val is None:
            continue
        valid_history.append(val)
        if len(valid_history) < rank_window:
            continue
        win = valid_history[-rank_window:]
        le_count = sum(1 for v in win if v <= val)
        pct_out[k] = 100.0 * le_count / len(win)
        mean_atr = sum(win) / len(win)
        ratio_out[k] = val / mean_atr if mean_atr > 0.0 else 1.0

    return {"percentile": pct_out, "atr_ratio": ratio_out}


def compute_indicator_series(
    spec: IndicatorSpec, bars: list[Bar], base_timeframe: str
) -> dict[str, list[float | None]]:
    """Evaluate a declared indicator causally across ``bars``."""
    t = spec.type
    p = spec.params
    if t == "EMA":
        vals = [_bar_source(b, str(p.get("source", "close"))) for b in bars]
        return {"value": _sma_seeded_ema(vals, int(p["period"]))}
    if t == "SMA":
        vals = [_bar_source(b, str(p.get("source", "close"))) for b in bars]
        return {"value": _sma_series(vals, int(p["period"]))}
    if t == "RSI":
        vals = [_bar_source(b, str(p.get("source", "close"))) for b in bars]
        return {"value": _wilder_rsi(vals, int(p["period"]))}
    if t == "ATR":
        return {"value": _wilder_atr(bars, int(p["period"]))}
    if t == "ADX":
        return _wilder_adx(bars, int(p["period"]))
    if t == "BollingerBands":
        vals = [_bar_source(b, str(p.get("source", "close"))) for b in bars]
        return _bollinger_bands(vals, int(p["period"]), float(p["std_dev"]))
    if t == "DonchianChannel":
        return _donchian_channel(bars, int(p["period"]))
    if t == "MACD":
        closes = [float(b.close) for b in bars]
        return _macd(closes, int(p["fast_period"]), int(p["slow_period"]), int(p["signal_period"]))
    if t == "SessionRangeBox":
        return _session_range_box(
            bars, base_timeframe, int(p["session_start_utc"]), int(p["session_end_utc"])
        )
    if t == "HigherTimeframeEMA":
        return {
            "value": _higher_timeframe_ema(
                bars,
                base_timeframe,
                str(p["htf"]),
                int(p["period"]),
                str(p.get("source", "close")),
            )
        }
    if t == "SwingPivotStructure":
        return _swing_pivot_structure(bars, int(p["left_bars"]), int(p["right_lag"]))
    if t == "FairValueGap":
        return _fair_value_gap(
            bars,
            float(p["min_body_atr"]),
            int(p["max_age_bars"]),
            int(p["atr_period"]),
        )
    if t == "SessionVWAP":
        return _session_vwap(bars, int(p["session_start_utc"]))
    if t == "AtrPercentileRegime":
        return _atr_percentile_regime(bars, int(p["atr_period"]), int(p["rank_window"]))
    raise InvalidDslDefinition(f"Unsupported indicator type {t!r}")
