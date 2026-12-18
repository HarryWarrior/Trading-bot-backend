"""Unit tests for causal T-1 -> T open fills and pessimistic SL-before-TP collisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from backtester_service.domain.models import BacktestConfig, Bar, CausalSignal, RiskConfig
from backtester_service.domain.simulator import run_causal_simulation

T0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


def _bar(idx: int, o: str, h: str, lo: str, c: str) -> Bar:
    return Bar(
        time=T0 + timedelta(minutes=15 * idx),
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=100,
    )


def test_signal_on_bar_0_executes_at_bar_1_open_never_on_bar_0():
    bars = [
        _bar(0, "1.1000", "1.1020", "1.0990", "1.1015"),
        _bar(1, "1.1030", "1.1090", "1.1020", "1.1080"),
        _bar(2, "1.1080", "1.1100", "1.1070", "1.1090"),
    ]
    signals = [
        CausalSignal(
            bar_index=0,
            time=bars[0].time,
            desired_side="BUY",
            volume_lots=Decimal("0.10"),
            sl_distance=Decimal("0.0050"),
            tp_distance=Decimal("0.0040"),
            reason="entry_bar_0",
        ),
        CausalSignal(
            bar_index=1, time=bars[1].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
        CausalSignal(
            bar_index=2, time=bars[2].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        spread_points=10,
        slippage_points=2,
        commission_per_lot=Decimal("7.00"),
        point=Decimal("0.0001"),
        contract_size=Decimal("100000"),
    )
    # 1 pip/point = 0.0001 here: spread=0.0010 (half=0.0005), slippage=0.0002 -> BUY entry = 1.1030 + 0.0005 + 0.0002 = 1.1037
    result = run_causal_simulation(bars, signals, cfg)

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.entry_time == bars[1].time
    assert trade.entry_price == Decimal("1.10370")
    assert trade.exit_reason == "TP"
    assert trade.commission == Decimal("0.70")
    assert trade.gross_pnl == Decimal("40.00")
    assert trade.net_pnl == Decimal("39.30")
    assert result.final_balance == Decimal("5039.30")
    assert result.ambiguous_bars_count == 0


@pytest.mark.parametrize("close_price", ["1.1095", "1.0905"])  # bullish AND bearish bar
def test_intra_bar_sl_tp_collision_always_resolves_pessimistically_sl_first(close_price: str):
    bars = [
        _bar(0, "1.1000", "1.1010", "1.0990", "1.1005"),
        # Entry at bar 1 open = 1.1000. Both SL (0.9950? no, 1.0950) and TP (1.1050) hit on bar 1!
        _bar(1, "1.1000", "1.1100", "1.0900", close_price),
    ]
    signals = [
        CausalSignal(
            bar_index=0,
            time=bars[0].time,
            desired_side="BUY",
            volume_lots=Decimal("0.10"),
            sl_distance=Decimal("0.0050"),
            tp_distance=Decimal("0.0050"),
            reason="collision",
        ),
        CausalSignal(
            bar_index=1, time=bars[1].time, desired_side="BUY", volume_lots=Decimal("0.10")
        ),
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        point=Decimal("0.0001"),
        contract_size=Decimal("100000"),
    )
    result = run_causal_simulation(bars, signals, cfg)

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.exit_reason == "SL"
    assert trade.intra_bar_ambiguous is True
    assert trade.net_pnl < 0
    assert result.ambiguous_bars_count == 1


def test_short_sl_tp_collision_also_resolves_sl_first():
    bars = [
        _bar(0, "1.1000", "1.1010", "1.0990", "1.0995"),
        _bar(1, "1.1000", "1.1080", "1.0920", "1.0930"),  # closes low (would favor TP if naive)
    ]
    signals = [
        CausalSignal(
            bar_index=0,
            time=bars[0].time,
            desired_side="SELL",
            volume_lots=Decimal("0.10"),
            sl_distance=Decimal("0.0050"),
            tp_distance=Decimal("0.0050"),
        ),
        CausalSignal(
            bar_index=1, time=bars[1].time, desired_side="SELL", volume_lots=Decimal("0.10")
        ),
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        point=Decimal("0.0001"),
        contract_size=Decimal("100000"),
    )
    result = run_causal_simulation(bars, signals, cfg)
    assert result.trades[0].exit_reason == "SL"
    assert result.ambiguous_bars_count == 1


def test_signal_exit_long_and_exit_short_close_at_next_bar_open():
    bars = [
        _bar(0, "1.1000", "1.1010", "1.0990", "1.1005"),
        _bar(1, "1.1010", "1.1030", "1.1005", "1.1025"),
        _bar(2, "1.1040", "1.1050", "1.1030", "1.1035"),
        _bar(3, "1.1035", "1.1040", "1.1010", "1.1015"),
        _bar(4, "1.1010", "1.1020", "1.1000", "1.1015"),
    ]
    signals = [
        CausalSignal(
            bar_index=0,
            time=bars[0].time,
            desired_side="BUY",
            volume_lots=Decimal("0.10"),
            sl_distance=Decimal("0.0100"),
            tp_distance=Decimal("0.0200"),
        ),
        CausalSignal(
            bar_index=1,
            time=bars[1].time,
            desired_side=None,
            volume_lots=Decimal("0.10"),
            exit_long=True,
            reason="dsl_exit",
        ),
        CausalSignal(
            bar_index=2,
            time=bars[2].time,
            desired_side="SELL",
            volume_lots=Decimal("0.10"),
            sl_distance=Decimal("0.0100"),
            tp_distance=Decimal("0.0200"),
        ),
        CausalSignal(
            bar_index=3,
            time=bars[3].time,
            desired_side=None,
            volume_lots=Decimal("0.10"),
            context={"exit_short": "true"},
            reason="dsl_exit",
        ),
        CausalSignal(
            bar_index=4, time=bars[4].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        point=Decimal("0.0001"),
        contract_size=Decimal("100000"),
    )
    result = run_causal_simulation(bars, signals, cfg)
    assert len(result.trades) == 2
    assert result.trades[0].side == "BUY"
    assert result.trades[0].exit_time == bars[2].time
    assert result.trades[0].exit_price == Decimal("1.10400")
    assert result.trades[0].exit_reason == "SIGNAL"
    assert result.trades[1].side == "SELL"
    assert result.trades[1].exit_time == bars[4].time
    assert result.trades[1].exit_price == Decimal("1.10100")
    assert result.trades[1].exit_reason == "SIGNAL"


def test_zero_atr_guard_skips_entry_when_sl_mode_is_atr_multiple():
    bars = [
        _bar(0, "1.1000", "1.1000", "1.1000", "1.1000"),
        _bar(1, "1.1000", "1.1000", "1.1000", "1.1000"),
        _bar(2, "1.1000", "1.1000", "1.1000", "1.1000"),
    ]
    signals = [
        CausalSignal(
            bar_index=0,
            time=bars[0].time,
            desired_side="BUY",
            volume_lots=Decimal("0.10"),
            context={"atr": "0.00000"},
        ),
        CausalSignal(
            bar_index=1, time=bars[1].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
        CausalSignal(
            bar_index=2, time=bars[2].time, desired_side=None, volume_lots=Decimal("0.10")
        ),
    ]
    cfg = BacktestConfig(
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        spread_points=0,
        slippage_points=0,
        commission_per_lot=Decimal("0.00"),
        risk_config=RiskConfig(
            sl_mode="atr_multiple",
            sl_atr_mult=Decimal("1.5"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="risk_pct_equity",
            risk_pct=Decimal("1.0"),
        ),
    )
    result = run_causal_simulation(bars, signals, cfg)
    assert result.trades == []
    assert result.skipped_risk_too_small_count == 1
