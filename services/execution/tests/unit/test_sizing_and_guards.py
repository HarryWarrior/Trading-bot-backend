"""Unit tests for pure Decimal sizing, SL/TP resolution, and ExecutionGuards parity."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from execution_service.domain.models import BarData, QuoteData
from execution_service.domain.sizing import (
    ExecutionGuards,
    RiskConfig,
    causal_atr,
    compute_order_volume,
    compute_sl_tp_prices,
    evaluate_execution_guards,
    resolve_pip_size,
    resolve_sl_tp_distances,
)


def _quote(
    symbol: str,
    *,
    bid: str,
    ask: str,
    point: str,
    tick_size: str,
    tick_value: str,
    contract_size: str = "100000",
    volume_min: str = "0.01",
    volume_step: str = "0.01",
    volume_max: str = "100.00",
) -> QuoteData:
    return QuoteData(
        symbol=symbol,
        bid=Decimal(bid),
        ask=Decimal(ask),
        point=Decimal(point),
        volume_min=Decimal(volume_min),
        volume_step=Decimal(volume_step),
        volume_max=Decimal(volume_max),
        tick_time=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        contract_size=Decimal(contract_size),
        tick_size=Decimal(tick_size),
        tick_value=Decimal(tick_value),
    )


def test_resolve_sl_tp_distances_atr_and_pips_modes():
    atr = Decimal("0.00200")
    pip = Decimal("0.0001")

    rc_atr = RiskConfig(
        sl_mode="atr_multiple",
        sl_atr_mult=Decimal("1.5"),
        tp_mode="rr_multiple",
        target_rr=Decimal("2.0"),
    )
    sl_d, tp_d = resolve_sl_tp_distances(rc_atr, atr=atr, pip_size=pip)
    assert sl_d == Decimal("0.00300")
    assert tp_d == Decimal("0.00600")

    rc_pips = RiskConfig(
        sl_mode="pips",
        sl_pips=Decimal("25"),
        tp_mode="pips",
        tp_pips=Decimal("50"),
    )
    sl_p, tp_p = resolve_sl_tp_distances(rc_pips, atr=atr, pip_size=pip)
    assert sl_p == Decimal("0.0025")
    assert tp_p == Decimal("0.0050")

    rc_tp_atr = RiskConfig(
        sl_mode="pips",
        sl_pips=Decimal("20"),
        tp_mode="atr_multiple",
        tp_atr_mult=Decimal("3.0"),
    )
    sl_t, tp_t = resolve_sl_tp_distances(rc_tp_atr, atr=atr, pip_size=pip)
    assert sl_t == Decimal("0.0020")
    assert tp_t == Decimal("0.00600")


def test_compute_order_volume_fixed_lots_and_caps():
    quote = _quote(
        "EURUSD",
        bid="1.10000",
        ask="1.10012",
        point="0.00001",
        tick_size="0.00001",
        tick_value="1.00",
    )
    rc = RiskConfig(sizing_mode="fixed_lots", fixed_lots=Decimal("0.35"))
    res = compute_order_volume(
        rc,
        quote=quote,
        account_equity=Decimal("10000.00"),
        sl_distance=Decimal("0.00200"),
        max_position_lots=Decimal("0.25"),
    )
    assert res.status == "OK"
    assert res.volume_lots == Decimal("0.25")
    assert res.clamped_to_max is True


@pytest.mark.parametrize(
    ("symbol", "bid", "ask", "point", "tick_size", "tick_value", "contract", "sl_dist", "expected"),
    [
        # EURUSD: sl_dist=0.00200 -> 200 ticks * $1.00 = $200/lot; 1% of $10000=$100 -> 0.50 lots
        ("EURUSD", "1.10000", "1.10010", "0.00001", "0.00001", "1.00", "100000", "0.00200", "0.50"),
        # USDJPY: sl_dist=0.300 -> 300 ticks * $0.6666667 = $200/lot; $100 budget -> 0.50 lots
        ("USDJPY", "150.000", "150.015", "0.001", "0.001", "0.6666667", "100000", "0.300", "0.49"),
        # GOLD (XAUUSD alias): sl_dist=5.00 -> 500 ticks * $1.00 = $500/lot; $100 budget -> 0.20 lots
        ("GOLD", "2650.00", "2650.25", "0.01", "0.01", "1.00", "100", "5.00", "0.20"),
        # US100Cash: sl_dist=40.00 -> 4000 ticks * $0.01 = $40/lot; $100 budget -> 2.50 lots
        ("US100Cash", "20000.00", "20001.00", "0.01", "0.01", "0.01", "1", "40.00", "2.50"),
    ],
)
def test_compute_order_volume_risk_pct_across_asset_classes(
    symbol: str,
    bid: str,
    ask: str,
    point: str,
    tick_size: str,
    tick_value: str,
    contract: str,
    sl_dist: str,
    expected: str,
):
    quote = _quote(
        symbol,
        bid=bid,
        ask=ask,
        point=point,
        tick_size=tick_size,
        tick_value=tick_value,
        contract_size=contract,
    )
    rc = RiskConfig(sizing_mode="risk_pct_equity", risk_pct=Decimal("1.0"))
    res = compute_order_volume(
        rc,
        quote=quote,
        account_equity=Decimal("10000.00"),
        sl_distance=Decimal(sl_dist),
        max_position_lots=Decimal("10.00"),
    )
    assert res.status == "OK"
    assert res.volume_lots == Decimal(expected)


def test_compute_order_volume_risk_usd_fixed_and_skipped_too_small_vs_floor_override():
    quote = _quote(
        "GOLD",
        bid="2650.00",
        ask="2650.25",
        point="0.01",
        tick_size="0.01",
        tick_value="1.00",
        contract_size="100",
    )
    # $5 risk budget with $1000/lot SL ($10.00 move) -> 0.005 lots < 0.01 volume_min
    rc = RiskConfig(sizing_mode="risk_usd_fixed", risk_usd=Decimal("5.00"))

    strict_res = compute_order_volume(
        rc,
        quote=quote,
        account_equity=Decimal("1000.00"),
        sl_distance=Decimal("10.00"),
        allow_min_lot_floor_override=False,
    )
    assert strict_res.status == "SKIPPED_RISK_TOO_SMALL"
    assert strict_res.volume_lots is None

    floor_res = compute_order_volume(
        rc,
        quote=quote,
        account_equity=Decimal("1000.00"),
        sl_distance=Decimal("10.00"),
        allow_min_lot_floor_override=True,
    )
    assert floor_res.status == "OK"
    assert floor_res.volume_lots == Decimal("0.01")
    assert floor_res.clamped_to_min_lot is True


def test_execution_guards_session_spread_and_ratio():
    quote = _quote(
        "EURUSD",
        bid="1.10000",
        ask="1.10040",  # 4.0 pips spread
        point="0.00001",
        tick_size="0.00001",
        tick_value="1.00",
    )
    pip = resolve_pip_size(quote.symbol, quote.point)
    assert pip == Decimal("0.0001")

    # Outside session 08..17 UTC
    guards_sess = ExecutionGuards(session_start_utc=8, session_end_utc=17)
    res_sess = evaluate_execution_guards(
        guards_sess,
        quote=quote,
        bar_time=datetime(2026, 6, 1, 20, 0, tzinfo=UTC),
        sl_distance=Decimal("0.0050"),
        pip_size=pip,
    )
    assert res_sess.allowed is False
    assert res_sess.reason == "SESSION_BLOCKED"

    # Spread (4.0 pips) > max_spread_pips (2.5)
    guards_spread = ExecutionGuards(max_spread_pips=Decimal("2.5"))
    res_spread = evaluate_execution_guards(
        guards_spread,
        quote=quote,
        bar_time=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        sl_distance=Decimal("0.0050"),
        pip_size=pip,
    )
    assert res_spread.allowed is False
    assert res_spread.reason == "MAX_SPREAD_EXCEEDED"

    # Spread (4.0 pips) / SL (20 pips) = 0.20 > 0.15
    guards_ratio = ExecutionGuards(max_spread_to_sl_ratio=Decimal("0.15"))
    res_ratio = evaluate_execution_guards(
        guards_ratio,
        quote=quote,
        bar_time=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        sl_distance=Decimal("0.0020"),
        pip_size=pip,
    )
    assert res_ratio.allowed is False
    assert res_ratio.reason == "SPREAD_TO_SL_RATIO_EXCEEDED"

    # Spread (4.0 pips) / SL (40 pips) = 0.10 <= 0.15 -> allowed
    res_ok = evaluate_execution_guards(
        guards_ratio,
        quote=quote,
        bar_time=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        sl_distance=Decimal("0.0040"),
        pip_size=pip,
    )
    assert res_ok.allowed is True


def test_causal_atr_and_sl_tp_price_quantization():
    bars = [
        BarData(
            time=datetime(2026, 6, 1, h, 0, tzinfo=UTC),
            open=Decimal("1.10000"),
            high=Decimal("1.10200"),
            low=Decimal("1.09900"),
            close=Decimal("1.10100"),
        )
        for h in range(5)
    ]
    atr = causal_atr(bars, period=14)
    assert atr == Decimal("0.00300")

    sl, tp = compute_sl_tp_prices(
        side="BUY",
        entry_price=Decimal("1.10100"),
        sl_distance=Decimal("0.00253"),
        tp_distance=Decimal("0.00506"),
        tick_size=Decimal("0.00001"),
    )
    assert sl == Decimal("1.09847")
    assert tp == Decimal("1.10606")
