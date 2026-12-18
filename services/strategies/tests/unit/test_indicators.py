"""Unit tests for the 10 pure-Python causal indicators and zero-lookahead invariants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from strategies_service.domain.dsl import IndicatorSpec
from strategies_service.domain.indicators import compute_indicator_series
from strategies_service.domain.models import Bar


def _mk_bars(
    closes: list[str],
    *,
    start: datetime | None = None,
    step_minutes: int = 15,
    spread: str = "0.0005",
) -> list[Bar]:
    t0 = start or datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    s = Decimal(spread)
    out: list[Bar] = []
    for i, c in enumerate(closes):
        px = Decimal(c)
        out.append(
            Bar(
                time=t0 + timedelta(minutes=step_minutes * i),
                open=px,
                high=px + s,
                low=px - s,
                close=px,
                volume=100,
            )
        )
    return out


def test_sma_and_sma_seeded_ema():
    bars = _mk_bars(["10", "20", "30", "40", "50"])
    sma = compute_indicator_series(
        IndicatorSpec(id="sma3", type="SMA", params={"period": 3, "source": "close"}),
        bars,
        "M15",
    )["value"]
    assert sma[:2] == [None, None]
    assert sma[2:] == [pytest.approx(20.0), pytest.approx(30.0), pytest.approx(40.0)]

    ema = compute_indicator_series(
        IndicatorSpec(id="ema3", type="EMA", params={"period": 3, "source": "close"}),
        bars,
        "M15",
    )["value"]
    assert ema[:2] == [None, None]
    assert ema[2] == pytest.approx(20.0)  # SMA seed of [10, 20, 30]
    alpha = 2.0 / 4.0  # 0.5
    e3 = alpha * 40.0 + (1 - alpha) * 20.0  # 30.0
    e4 = alpha * 50.0 + (1 - alpha) * e3  # 40.0
    assert ema[3] == pytest.approx(e3)
    assert ema[4] == pytest.approx(e4)


def test_wilder_rsi_flat_bar_and_extremes():
    flat_bars = _mk_bars(["1.1000"] * 8, spread="0")
    rsi_flat = compute_indicator_series(
        IndicatorSpec(id="rsi5", type="RSI", params={"period": 5, "source": "close"}),
        flat_bars,
        "M15",
    )["value"]
    assert rsi_flat[:5] == [None] * 5
    assert rsi_flat[5:] == [50.0, 50.0, 50.0]

    up_bars = _mk_bars(["1.10", "1.11", "1.12", "1.13", "1.14", "1.15"])
    rsi_up = compute_indicator_series(
        IndicatorSpec(id="rsi3", type="RSI", params={"period": 3, "source": "close"}),
        up_bars,
        "M15",
    )["value"]
    assert rsi_up[-1] == pytest.approx(100.0)

    down_bars = _mk_bars(["1.15", "1.14", "1.13", "1.12", "1.11", "1.10"])
    rsi_down = compute_indicator_series(
        IndicatorSpec(id="rsi3", type="RSI", params={"period": 3, "source": "close"}),
        down_bars,
        "M15",
    )["value"]
    assert rsi_down[-1] == pytest.approx(0.0)


def test_atr_adx_bollinger_donchian_and_macd():
    # Bollinger ddof=0 + middle == 0 guard
    bb_bars = _mk_bars(["10", "12", "14", "16"])
    bb = compute_indicator_series(
        IndicatorSpec(
            id="bb4",
            type="BollingerBands",
            params={"period": 4, "std_dev": 2.0, "source": "close"},
        ),
        bb_bars,
        "M15",
    )
    assert bb["middle"][3] == pytest.approx(13.0)
    # population std of [10, 12, 14, 16] = sqrt((9+1+1+9)/4) = sqrt(5)
    std = 5.0**0.5
    assert bb["upper"][3] == pytest.approx(13.0 + 2.0 * std)
    assert bb["lower"][3] == pytest.approx(13.0 - 2.0 * std)
    assert bb["bandwidth"][3] == pytest.approx((4.0 * std) / 13.0)

    zero_bars = _mk_bars(["0", "0", "0", "0"], spread="0")
    bb_zero = compute_indicator_series(
        IndicatorSpec(
            id="bb4z",
            type="BollingerBands",
            params={"period": 4, "std_dev": 2.0, "source": "close"},
        ),
        zero_bars,
        "M15",
    )
    assert bb_zero["bandwidth"][3] == 0.0

    # DonchianChannel
    dc = compute_indicator_series(
        IndicatorSpec(id="dc3", type="DonchianChannel", params={"period": 3}),
        _mk_bars(["10", "15", "12"], spread="1"),
        "M15",
    )
    assert dc["high"][2] == pytest.approx(16.0)
    assert dc["low"][2] == pytest.approx(9.0)
    assert dc["middle"][2] == pytest.approx(12.5)

    # ATR & ADX on strong uptrend
    trend_bars = _mk_bars([str(100 + i * 2) for i in range(15)], spread="0.5")
    atr = compute_indicator_series(
        IndicatorSpec(id="atr5", type="ATR", params={"period": 5}),
        trend_bars,
        "M15",
    )["value"]
    assert atr[4] is not None and atr[5] > 0

    adx = compute_indicator_series(
        IndicatorSpec(id="adx4", type="ADX", params={"period": 4}),
        trend_bars,
        "M15",
    )
    assert adx["adx"][7] is not None
    assert adx["plus_di"][7] > adx["minus_di"][7]

    # MACD SMA-seeded
    macd = compute_indicator_series(
        IndicatorSpec(
            id="macd",
            type="MACD",
            params={"fast_period": 3, "slow_period": 5, "signal_period": 3},
        ),
        trend_bars,
        "M15",
    )
    assert macd["line"][4] is not None
    assert macd["signal"][5] is None
    assert macd["signal"][6] is not None
    assert macd["hist"][6] == pytest.approx(macd["line"][6] - macd["signal"][6])


def test_session_range_box_zero_lookahead_wrap_and_gap():
    # Day 1: 00:00..06:45 M15 (28 bars) with high=1.1050, low=1.1000, then 07:00..10:00
    t0 = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    bars: list[Bar] = []
    for idx in range(40):
        ts = t0 + timedelta(minutes=15 * idx)
        if ts.hour < 7:
            bars.append(
                Bar(
                    time=ts,
                    open=Decimal("1.1020"),
                    high=Decimal("1.1050") if idx == 10 else Decimal("1.1030"),
                    low=Decimal("1.1000") if idx == 20 else Decimal("1.1010"),
                    close=Decimal("1.1020"),
                    volume=100,
                )
            )
        else:
            bars.append(
                Bar(
                    time=ts,
                    open=Decimal("1.1040"),
                    high=Decimal("1.1080"),
                    low=Decimal("1.1030"),
                    close=Decimal("1.1070"),
                    volume=100,
                )
            )

    spec = IndicatorSpec(
        id="asian_box",
        type="SessionRangeBox",
        params={"session_start_utc": 0, "session_end_utc": 7},
    )
    res = compute_indicator_series(spec, bars, "M15")
    # During active session (idx 0..27): is_ready == 0, high/low/midpoint == None
    assert all(res["is_ready"][i] == 0.0 for i in range(28))
    assert all(res["high"][i] is None for i in range(28))
    # At 07:00 UTC (idx 28) onwards: box is frozen and ready
    assert res["is_ready"][28] == 1.0
    assert res["high"][28] == pytest.approx(1.1050)
    assert res["low"][28] == pytest.approx(1.1000)
    assert res["midpoint"][28] == pytest.approx(1.1025)

    # Gap / weekend: bars ONLY from 08:00..11:00 UTC (no 00..07 session bars) -> is_ready == 0
    gap_bars = _mk_bars(["1.1020"] * 12, start=datetime(2026, 3, 2, 8, 0, tzinfo=UTC))
    gap_res = compute_indicator_series(spec, gap_bars, "M15")
    assert all(v == 0.0 for v in gap_res["is_ready"])
    assert all(v is None for v in gap_res["high"])

    # Overnight wrap 22..06 on H1
    wrap_spec = IndicatorSpec(
        id="ny_wrap",
        type="SessionRangeBox",
        params={"session_start_utc": 22, "session_end_utc": 6},
    )
    t_wrap = datetime(2026, 3, 2, 22, 0, tzinfo=UTC)
    wrap_bars = [
        Bar(
            time=t_wrap + timedelta(hours=h),
            open=Decimal("1.1010"),
            high=Decimal("1.1090") if h == 3 else Decimal("1.1020"),
            low=Decimal("1.0980") if h == 5 else Decimal("1.1000"),
            close=Decimal("1.1010"),
            volume=100,
        )
        for h in range(12)  # 22:00 .. 09:00 next day
    ]
    wrap_res = compute_indicator_series(wrap_spec, wrap_bars, "H1")
    assert all(wrap_res["is_ready"][i] == 0.0 for i in range(8))  # 22..05 active
    assert wrap_res["is_ready"][8] == 1.0  # 06:00 UTC completed
    assert wrap_res["high"][8] == pytest.approx(1.1090)
    assert wrap_res["low"][8] == pytest.approx(1.0980)


def test_higher_timeframe_ema_zero_lookahead_and_truncation_parity():
    # Base M15, HTF H1, period 3:
    # H1 bar 0 (00:00..00:45) close = 1.1000
    # H1 bar 1 (01:00..01:45) close = 1.1100
    # H1 bar 2 (02:00..02:45) close = 1.1200 -> SMA(3) = 1.1100 at index 11 (02:45)
    # H1 bar 3 (03:00..03:45) has violent move at 03:45 (close=1.5000) -> MUST NOT leak into 03:00..03:30!
    t0 = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    closes = (
        ["1.1010", "1.1020", "1.1030", "1.1000"]  # 00:00..00:45 -> H1 close 1.1000
        + ["1.1050", "1.1060", "1.1070", "1.1100"]  # 01:00..01:45 -> H1 close 1.1100
        + ["1.1150", "1.1160", "1.1170", "1.1200"]  # 02:00..02:45 -> H1 close 1.1200
        + ["1.1210", "1.1220", "1.1230", "1.5000"]  # 03:00..03:45 -> H1 close 1.5000
    )
    bars = _mk_bars(closes, start=t0, step_minutes=15)
    spec = IndicatorSpec(
        id="htf_ema3",
        type="HigherTimeframeEMA",
        params={"htf": "H1", "period": 3, "source": "close"},
    )
    full = compute_indicator_series(spec, bars, "M15")["value"]

    assert all(full[i] is None for i in range(11))
    assert full[11] == pytest.approx(1.1100)  # 02:45 close_time == 03:00 -> 3rd H1 bar closed
    # At 03:00, 03:15, 03:30 (indices 12, 13, 14), H1 bar 3 is NOT closed yet!
    assert full[12] == pytest.approx(1.1100)
    assert full[13] == pytest.approx(1.1100)
    assert full[14] == pytest.approx(1.1100)
    # At 03:45 (index 15), H1 bar 3 closes at 04:00 -> EMA updates with 1.5000
    assert full[15] == pytest.approx(0.5 * 1.5000 + 0.5 * 1.1100)

    # Prefix truncation parity
    for k in range(len(bars)):
        prefix = compute_indicator_series(spec, bars[: k + 1], "M15")["value"]
        assert prefix == full[: k + 1]


def test_swing_pivot_structure_zero_lookahead_bos_choch_and_truncation_parity():
    t0 = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    # Build clear swing low -> swing high -> BOS up -> CHoCH down
    prices = [
        ("1.1050", "1.1060", "1.1040", "1.1050"),
        ("1.1040", "1.1050", "1.1030", "1.1040"),
        ("1.1030", "1.1040", "1.1020", "1.1030"),
        ("1.1020", "1.1025", "1.1000", "1.1010"),  # idx 3: swing low 1.1000
        ("1.1015", "1.1035", "1.1010", "1.1030"),
        ("1.1030", "1.1045", "1.1020", "1.1040"),
        ("1.1040", "1.1060", "1.1035", "1.1055"),
        ("1.1055", "1.1080", "1.1050", "1.1070"),  # idx 7: swing high 1.1080
        ("1.1070", "1.1072", "1.1045", "1.1050"),
        ("1.1050", "1.1060", "1.1040", "1.1045"),  # idx 9: confirms swing high at idx 7 (lag=2)
        ("1.1045", "1.1095", "1.1042", "1.1090"),  # idx 10: closes > 1.1080 -> BOS up (trend=+1)
        (
            "1.1090",
            "1.1092",
            "1.0990",
            "1.0995",
        ),  # idx 11: closes < 1.1000 -> CHoCH down (trend=-1)
    ]
    bars = [
        Bar(
            time=t0 + timedelta(minutes=15 * i),
            open=Decimal(o),
            high=Decimal(h),
            low=Decimal(lo),
            close=Decimal(c),
            volume=100,
        )
        for i, (o, h, lo, c) in enumerate(prices)
    ]
    spec = IndicatorSpec(
        id="swing",
        type="SwingPivotStructure",
        params={"left_bars": 3, "right_lag": 2},
    )
    full = compute_indicator_series(spec, bars, "M15")

    # Swing high 1.1080 at idx 7 must NOT be visible before idx 9 (7 + right_lag=2)
    assert full["last_swing_high"][8] is None
    assert full["last_swing_high"][9] == pytest.approx(1.1080)
    assert full["bos_confirmed"][10] == 1.0
    assert full["trend_state"][10] == 1.0
    assert full["choch_confirmed"][11] == 1.0
    assert full["trend_state"][11] == -1.0

    for k in range(len(bars)):
        prefix = compute_indicator_series(spec, bars[: k + 1], "M15")
        assert prefix == {key: vals[: k + 1] for key, vals in full.items()}


def test_fair_value_gap_persistence_mitigation_and_truncation_parity():
    t0 = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    # 6 warm bars + strong bullish displacement at idx 7 creating bull FVG: high[6]=1.1010, low[8]=1.1035
    bars: list[Bar] = []
    for i in range(6):
        bars.append(
            Bar(
                time=t0 + timedelta(minutes=15 * i),
                open=Decimal("1.1000"),
                high=Decimal("1.1008"),
                low=Decimal("1.0998"),
                close=Decimal("1.1004"),
                volume=100,
            )
        )
    # k-2 (idx 6)
    bars.append(
        Bar(
            time=t0 + timedelta(minutes=15 * 6),
            open=Decimal("1.1004"),
            high=Decimal("1.1010"),
            low=Decimal("1.1000"),
            close=Decimal("1.1008"),
            volume=100,
        )
    )
    # k-1 (idx 7): large bullish body >= 0.75 * ATR
    bars.append(
        Bar(
            time=t0 + timedelta(minutes=15 * 7),
            open=Decimal("1.1008"),
            high=Decimal("1.1045"),
            low=Decimal("1.1007"),
            close=Decimal("1.1040"),
            volume=300,
        )
    )
    # k (idx 8): low[8] = 1.1035 > high[6] = 1.1010 -> bull FVG [1.1010, 1.1035]
    bars.append(
        Bar(
            time=t0 + timedelta(minutes=15 * 8),
            open=Decimal("1.1040"),
            high=Decimal("1.1050"),
            low=Decimal("1.1035"),
            close=Decimal("1.1045"),
            volume=150,
        )
    )
    # idx 9: holds inside FVG without breaking bull_bottom -> still active
    bars.append(
        Bar(
            time=t0 + timedelta(minutes=15 * 9),
            open=Decimal("1.1045"),
            high=Decimal("1.1045"),
            low=Decimal("1.1020"),
            close=Decimal("1.1030"),
            volume=150,
        )
    )
    # idx 10: closes below bull_bottom (1.1010) -> mitigated / invalidated
    bars.append(
        Bar(
            time=t0 + timedelta(minutes=15 * 10),
            open=Decimal("1.1030"),
            high=Decimal("1.1030"),
            low=Decimal("1.0990"),
            close=Decimal("1.0995"),
            volume=200,
        )
    )

    spec = IndicatorSpec(
        id="fvg",
        type="FairValueGap",
        params={"min_body_atr": 0.5, "max_age_bars": 20, "atr_period": 5},
    )
    full = compute_indicator_series(spec, bars, "M15")
    assert full["bull_active"][7] == 0.0
    assert full["bull_active"][8] == 1.0
    assert full["bull_bottom"][8] == pytest.approx(1.1010)
    assert full["bull_top"][8] == pytest.approx(1.1035)
    assert full["bull_mid"][8] == pytest.approx(1.10225)
    assert full["bull_active"][9] == 1.0
    assert full["bull_active"][10] == 0.0
    assert full["bull_top"][10] is None

    for k in range(len(bars)):
        prefix = compute_indicator_series(spec, bars[: k + 1], "M15")
        assert prefix == {key: vals[: k + 1] for key, vals in full.items()}


def test_session_vwap_and_atr_percentile_regime_causality():
    t0 = datetime(2026, 3, 2, 23, 0, tzinfo=UTC)
    bars: list[Bar] = []
    for i in range(40):
        px = Decimal("1.1000") + Decimal("0.0005") * (i % 6)
        spread_w = Decimal("0.0003") if i < 35 else Decimal("0.0030")
        bars.append(
            Bar(
                time=t0 + timedelta(minutes=15 * i),
                open=px,
                high=px + spread_w,
                low=px - spread_w,
                close=px + Decimal("0.0001"),
                volume=0 if i == 0 else 100 + i,
            )
        )

    vwap_spec = IndicatorSpec(id="vwap", type="SessionVWAP", params={"session_start_utc": 0})
    vwap_full = compute_indicator_series(vwap_spec, bars, "M15")
    # Bar 0 (23:00 UTC) and Bar 4 (00:00 UTC new session): vwap resets cleanly at 00:00 UTC
    assert vwap_full["vwap"][0] is not None
    tp_bar4 = float(bars[4].high + bars[4].low + bars[4].close) / 3.0
    assert vwap_full["vwap"][4] == pytest.approx(tp_bar4)
    assert vwap_full["upper_1sd"][5] >= vwap_full["vwap"][5] >= vwap_full["lower_1sd"][5]

    vol_spec = IndicatorSpec(
        id="vol",
        type="AtrPercentileRegime",
        params={"atr_period": 5, "rank_window": 20},
    )
    vol_full = compute_indicator_series(vol_spec, bars, "M15")
    # atr_period(5) first non-none at idx 4; rank_window(20) ready at idx 23 (24 bars = 5+20-1)
    assert vol_full["percentile"][22] is None
    assert vol_full["percentile"][23] is not None
    # High-volatility spike at end reaches top percentile
    assert vol_full["percentile"][-1] == pytest.approx(100.0)
    assert vol_full["atr_ratio"][-1] > 1.5

    for k in range(len(bars)):
        assert compute_indicator_series(vwap_spec, bars[: k + 1], "M15") == {
            key: vals[: k + 1] for key, vals in vwap_full.items()
        }
        assert compute_indicator_series(vol_spec, bars[: k + 1], "M15") == {
            key: vals[: k + 1] for key, vals in vol_full.items()
        }
