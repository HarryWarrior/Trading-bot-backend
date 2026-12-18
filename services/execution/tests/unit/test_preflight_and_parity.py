"""Unit tests for timeframe/weekend staleness, 7-check PreflightReport, and ParityDriftReport."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from execution_service.domain.circuit_breaker import (
    assess_data_quality_for_timeframe,
    is_fx_weekend,
)
from execution_service.domain.parity import (
    BaselineMetrics,
    DemoTradeSample,
    compute_parity_drift,
)
from execution_service.domain.preflight import (
    compute_required_warmup_bars,
    evaluate_preflight,
    extract_required_htf_timeframes,
)


def test_fx_weekend_and_timeframe_aware_staleness():
    # Saturday 14:00 UTC is weekend closure -> market_closed=True, is_stale=False
    sat = datetime(2026, 6, 6, 14, 0, tzinfo=UTC)
    assert is_fx_weekend(sat) is True
    dq_wknd = assess_data_quality_for_timeframe(
        latest_tick_time=datetime(2026, 6, 5, 21, 55, tzinfo=UTC),
        latest_bar_time=datetime(2026, 6, 5, 21, 0, tzinfo=UTC),
        timeframe="H1",
        now=sat,
    )
    assert dq_wknd.market_closed is True
    assert dq_wknd.is_stale is False

    # Monday 12:00 UTC, H1 tick 10 minutes old -> fresh for H1 (not tripped by 300s legacy limit)
    mon = datetime(2026, 6, 8, 12, 0, tzinfo=UTC)
    assert is_fx_weekend(mon) is False
    dq_h1 = assess_data_quality_for_timeframe(
        latest_tick_time=datetime(2026, 6, 8, 11, 50, tzinfo=UTC),
        latest_bar_time=datetime(2026, 6, 8, 11, 0, tzinfo=UTC),
        timeframe="H1",
        now=mon,
    )
    assert dq_h1.market_closed is False
    assert dq_h1.is_stale is False

    # D1 bar 4 hours old with no tick -> fresh for D1
    dq_d1 = assess_data_quality_for_timeframe(
        latest_tick_time=None,
        latest_bar_time=datetime(2026, 6, 8, 8, 0, tzinfo=UTC),
        timeframe="D1",
        now=mon,
    )
    assert dq_d1.is_stale is False

    # M5 tick 2 hours old -> stale
    dq_m5_stale = assess_data_quality_for_timeframe(
        latest_tick_time=datetime(2026, 6, 8, 10, 0, tzinfo=UTC),
        latest_bar_time=None,
        timeframe="M5",
        now=mon,
    )
    assert dq_m5_stale.is_stale is True


def test_warmup_fallback_and_htf_extraction():
    assert compute_required_warmup_bars(60, {"ema_period": 200}) == 60
    assert compute_required_warmup_bars(0, {"fast_period": 12, "slow_period": 50}) == 55
    assert compute_required_warmup_bars(0, {}) == 25

    definition = {
        "indicators": [
            {"id": "ema_fast", "type": "EMA", "params": {"period": 20}},
            {
                "id": "htf_trend",
                "type": "HigherTimeframeEMA",
                "params": {"htf": "H4", "period": 50},
            },
            {
                "id": "htf_daily",
                "type": "HigherTimeframeEMA",
                "params": {"htf": "d1", "period": 20},
            },
        ]
    }
    assert extract_required_htf_timeframes(definition) == ("D1", "H4")


def test_preflight_seven_checks_ready_and_blocking_reasons():
    report_ok = evaluate_preflight(
        deployment_id="dep-1",
        account_connected=True,
        heartbeat_age_seconds=15,
        account_trade_mode="demo",
        order_execution_enabled=True,
        broker_symbol="GOLD",
        broker_symbol_available=True,
        required_warmup_bars=50,
        available_bars=120,
        htf_warmup_ready=True,
        promotion_readiness_passed=True,
        promotion_readiness_reasons=(),
        kill_switch_active=False,
    )
    assert report_ok.ready is True
    assert report_ok.blocking_reasons == ()
    assert set(report_ok.checks.keys()) == {
        "ea_heartbeat_fresh",
        "trade_mode_is_demo",
        "order_execution_enabled",
        "broker_symbol_verified",
        "warmup_bars_ready",
        "promotion_readiness_passed",
        "kill_switch_clear",
    }

    report_fail = evaluate_preflight(
        deployment_id="dep-1",
        account_connected=True,
        heartbeat_age_seconds=10,
        account_trade_mode="real",
        order_execution_enabled=False,
        broker_symbol="GOLD",
        broker_symbol_available=False,
        required_warmup_bars=50,
        available_bars=10,
        htf_warmup_ready=False,
        promotion_readiness_passed=False,
        promotion_readiness_reasons=("Sharpe below threshold",),
        kill_switch_active=True,
    )
    assert report_fail.ready is False
    assert len(report_fail.blocking_reasons) == 6
    assert report_fail.checks["ea_heartbeat_fresh"].passed is True
    assert report_fail.checks["trade_mode_is_demo"].passed is False
    assert report_fail.checks["warmup_bars_ready"].passed is False


def test_parity_drift_statuses():
    baseline = BaselineMetrics(
        trades=30,
        win_rate_pct=Decimal("55.00"),
        avg_r=Decimal("0.4500"),
        expectancy_r=Decimal("0.4500"),
        profit_factor=Decimal("1.80"),
        assumed_spread_points=Decimal("12.0"),
        assumed_slippage_points=Decimal("2.0"),
        return_pct=Decimal("14.50"),
        max_drawdown_pct=Decimal("6.20"),
    )

    # Insufficient sample (< 5) stays in_sync with sufficient_sample=False
    small = compute_parity_drift(
        deployment_id="dep-1",
        baseline_backtest_run_id="run-1",
        baseline=baseline,
        trades=[DemoTradeSample(net_pnl_usd=Decimal("50"), r_multiple=Decimal("1.0"))],
        orders_queued=1,
        orders_filled=1,
    )
    assert small.sufficient_sample is False
    assert small.status == "in_sync"

    # In-sync sample
    in_sync_trades = [
        DemoTradeSample(
            net_pnl_usd=Decimal("100"),
            r_multiple=Decimal("1.2"),
            spread_points=Decimal("13"),
            slippage_points=Decimal("2"),
        ),
        DemoTradeSample(
            net_pnl_usd=Decimal("-80"),
            r_multiple=Decimal("-1.0"),
            spread_points=Decimal("12"),
            slippage_points=Decimal("2"),
        ),
        DemoTradeSample(
            net_pnl_usd=Decimal("120"),
            r_multiple=Decimal("1.4"),
            spread_points=Decimal("13"),
            slippage_points=Decimal("2"),
        ),
        DemoTradeSample(
            net_pnl_usd=Decimal("-80"),
            r_multiple=Decimal("-1.0"),
            spread_points=Decimal("12"),
            slippage_points=Decimal("2"),
        ),
        DemoTradeSample(
            net_pnl_usd=Decimal("150"),
            r_multiple=Decimal("1.7"),
            spread_points=Decimal("12"),
            slippage_points=Decimal("2"),
        ),
    ]
    rep_ok = compute_parity_drift(
        deployment_id="dep-1",
        baseline_backtest_run_id="run-1",
        baseline=baseline,
        trades=in_sync_trades,
        orders_queued=5,
        orders_filled=5,
    )
    assert rep_ok.sufficient_sample is True
    assert rep_ok.status == "in_sync"

    # High drift sample: all losses + wide spread
    high_drift_trades = [
        DemoTradeSample(
            net_pnl_usd=Decimal("-100"),
            r_multiple=Decimal("-1.0"),
            spread_points=Decimal("32"),
            slippage_points=Decimal("15"),
        )
        for _ in range(5)
    ]
    rep_high = compute_parity_drift(
        deployment_id="dep-1",
        baseline_backtest_run_id="run-1",
        baseline=baseline,
        trades=high_drift_trades,
        orders_queued=5,
        orders_filled=3,
    )
    assert rep_high.sufficient_sample is True
    assert rep_high.status == "high_drift"
