"""Unit tests for Spec 018 canonical live risk disclaimer and 8-check live preflight."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from execution_service.domain.deployment import (
    DemoMandate,
    Deployment,
    DeploymentMode,
    PendingSettlement,
)
from execution_service.domain.disclaimer import (
    LIVE_RISK_DISCLAIMER_VERSION,
    REQUIRED_DISCLAIMER_CLAUSE_KEYS,
    DisclaimerAcceptance,
    DisclaimerAcceptanceInput,
    get_canonical_live_disclaimer,
    validate_disclaimer_acceptance,
)
from execution_service.domain.errors import (
    DisclaimerVersionMismatch,
    LivePreflightFailed,
    MandateRejected,
    ManualResumeRequired,
    RiskDisclaimerRequired,
)
from execution_service.domain.parity import (
    ActualDemoMetrics,
    BaselineMetrics,
    DemoTradeSample,
    ParityDriftReport,
    compute_parity_drift,
)
from execution_service.domain.preflight import (
    LIVE_PREFLIGHT_CHECK_KEYS,
    evaluate_live_preflight,
)


def _baseline() -> BaselineMetrics:
    return BaselineMetrics(
        trades=30,
        win_rate_pct=Decimal("55.00"),
        avg_r=Decimal("0.4500"),
        expectancy_r=Decimal("0.4500"),
        profit_factor=Decimal("1.60"),
        assumed_spread_points=Decimal("12.00"),
        assumed_slippage_points=Decimal("2.00"),
        return_pct=Decimal("12.50"),
        max_drawdown_pct=Decimal("6.20"),
    )


def _ready_parity(
    *,
    status: str = "in_sync",
    sufficient_sample: bool = True,
    baseline: BaselineMetrics | None = None,
    unpriced_closures_count: int = 0,
) -> ParityDriftReport:
    return ParityDriftReport(
        deployment_id="dep-1",
        baseline_backtest_run_id="bt-1" if baseline is not None else None,
        status=status,  # type: ignore[arg-type]
        sufficient_sample=sufficient_sample,
        baseline=baseline,
        actual=ActualDemoMetrics(
            trades=10 if sufficient_sample else 2,
            win_rate_pct=Decimal("55.00"),
            avg_r=Decimal("0.4000"),
            expectancy_r=Decimal("0.4000"),
            profit_factor=Decimal("1.50"),
            actual_avg_spread_points=Decimal("12.00"),
            actual_avg_slippage_points=Decimal("2.00"),
            fill_rate_pct=Decimal("100.00"),
            net_pnl_usd=Decimal("400.00"),
        ),
        reasons=(),
        unpriced_closures_count=unpriced_closures_count,
    )


def test_canonical_disclaimer_is_deterministic_bilingual_and_has_4_clauses() -> None:
    d1 = get_canonical_live_disclaimer()
    d2 = get_canonical_live_disclaimer()

    assert d1.version == LIVE_RISK_DISCLAIMER_VERSION == "2026-12-v1"
    assert d1.sha256 == d2.sha256
    assert len(d1.sha256) == 64
    assert d1.title_en and d1.title_es
    assert d1.body_en and d1.body_es
    assert tuple(c.key for c in d1.required_clauses) == REQUIRED_DISCLAIMER_CLAUSE_KEYS
    assert len(d1.required_clauses) == 4
    for clause in d1.required_clauses:
        assert clause.label_en
        assert clause.label_es


def test_validate_disclaimer_acceptance_passes_and_returns_immutable_record() -> None:
    disclaimer = get_canonical_live_disclaimer()
    now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
    inp = DisclaimerAcceptanceInput(
        disclaimer_version=disclaimer.version,
        disclaimer_sha256=disclaimer.sha256,
        accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS,
        acknowledged_account_ref="mt5-real-01",
    )

    record = validate_disclaimer_acceptance(
        acceptance_id="acc-1",
        user_id="user-1",
        deployment_id="dep-1",
        target_account_ref="mt5-real-01",
        consent_phrase="  live mt5-real-01  ",
        disclaimer_input=inp,
        now=now,
    )

    assert isinstance(record, DisclaimerAcceptance)
    assert record.id == "acc-1"
    assert record.user_id == "user-1"
    assert record.deployment_id == "dep-1"
    assert record.disclaimer_version == disclaimer.version
    assert record.disclaimer_sha256 == disclaimer.sha256
    assert record.accepted_clauses == REQUIRED_DISCLAIMER_CLAUSE_KEYS
    assert record.acknowledged_account_ref == "mt5-real-01"
    assert record.consent_phrase == "live mt5-real-01"
    assert record.accepted_at == now


def test_validate_disclaimer_acceptance_errors() -> None:
    disclaimer = get_canonical_live_disclaimer()
    now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)

    with pytest.raises(RiskDisclaimerRequired) as exc_missing:
        validate_disclaimer_acceptance(
            acceptance_id="acc-1",
            user_id="user-1",
            deployment_id="dep-1",
            target_account_ref="mt5-real-01",
            consent_phrase="LIVE mt5-real-01",
            disclaimer_input=None,
            now=now,
        )
    assert exc_missing.value.http_status == 400
    assert exc_missing.value.code == "RISK_DISCLAIMER_REQUIRED"

    with pytest.raises(RiskDisclaimerRequired):
        validate_disclaimer_acceptance(
            acceptance_id="acc-1",
            user_id="user-1",
            deployment_id="dep-1",
            target_account_ref="mt5-real-01",
            consent_phrase="LIVE mt5-real-01",
            disclaimer_input=DisclaimerAcceptanceInput(
                disclaimer_version=disclaimer.version,
                disclaimer_sha256=disclaimer.sha256,
                accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS[:-1],
                acknowledged_account_ref="mt5-real-01",
            ),
            now=now,
        )

    with pytest.raises(RiskDisclaimerRequired):
        validate_disclaimer_acceptance(
            acceptance_id="acc-1",
            user_id="user-1",
            deployment_id="dep-1",
            target_account_ref="mt5-real-01",
            consent_phrase="LIVE mt5-real-01",
            disclaimer_input=DisclaimerAcceptanceInput(
                disclaimer_version=disclaimer.version,
                disclaimer_sha256=disclaimer.sha256,
                accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS,
                acknowledged_account_ref="mt5-other",
            ),
            now=now,
        )

    with pytest.raises(DisclaimerVersionMismatch) as exc_ver:
        validate_disclaimer_acceptance(
            acceptance_id="acc-1",
            user_id="user-1",
            deployment_id="dep-1",
            target_account_ref="mt5-real-01",
            consent_phrase="LIVE mt5-real-01",
            disclaimer_input=DisclaimerAcceptanceInput(
                disclaimer_version="2025-01-v0",
                disclaimer_sha256=disclaimer.sha256,
                accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS,
                acknowledged_account_ref="mt5-real-01",
            ),
            now=now,
        )
    assert exc_ver.value.http_status == 409
    assert exc_ver.value.code == "DISCLAIMER_VERSION_MISMATCH"

    with pytest.raises(DisclaimerVersionMismatch):
        validate_disclaimer_acceptance(
            acceptance_id="acc-1",
            user_id="user-1",
            deployment_id="dep-1",
            target_account_ref="mt5-real-01",
            consent_phrase="LIVE mt5-real-01",
            disclaimer_input=DisclaimerAcceptanceInput(
                disclaimer_version=disclaimer.version,
                disclaimer_sha256="0" * 64,
                accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS,
                acknowledged_account_ref="mt5-real-01",
            ),
            now=now,
        )

    with pytest.raises(MandateRejected):
        validate_disclaimer_acceptance(
            acceptance_id="acc-1",
            user_id="user-1",
            deployment_id="dep-1",
            target_account_ref="mt5-real-01",
            consent_phrase="YES I AGREE",
            disclaimer_input=DisclaimerAcceptanceInput(
                disclaimer_version=disclaimer.version,
                disclaimer_sha256=disclaimer.sha256,
                accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS,
                acknowledged_account_ref="mt5-real-01",
            ),
            now=now,
        )


def test_new_error_codes_and_http_statuses() -> None:
    assert RiskDisclaimerRequired.code == "RISK_DISCLAIMER_REQUIRED"
    assert RiskDisclaimerRequired.http_status == 400
    assert DisclaimerVersionMismatch.code == "DISCLAIMER_VERSION_MISMATCH"
    assert DisclaimerVersionMismatch.http_status == 409
    assert LivePreflightFailed.code == "LIVE_PREFLIGHT_FAILED"
    assert LivePreflightFailed.http_status == 409
    assert ManualResumeRequired.code == "MANUAL_RESUME_REQUIRED"
    assert ManualResumeRequired.http_status == 409


def test_evaluate_live_preflight_all_8_checks_pass() -> None:
    report = evaluate_live_preflight(
        deployment_id="dep-1",
        target_account_ref="mt5-real-01",
        target_broker_symbol="XAUUSD.pro",
        account_connected=True,
        heartbeat_age_seconds=12,
        account_trade_mode="real",
        order_execution_enabled=True,
        allow_real_execution=True,
        broker_symbol_available=True,
        required_warmup_bars=50,
        available_bars=120,
        htf_warmup_ready=True,
        promotion_readiness_passed=True,
        demo_trades_count=10,
        min_paper_trades=10,
        has_unresolved_mismatch=False,
        parity_report=_ready_parity(status="in_sync", baseline=_baseline()),
        demo_orders_queued=10,
        allow_min_lot_floor_override=False,
        kill_switch_active=False,
    )

    assert report.ready is True
    assert report.blocking_reasons == ()
    assert tuple(c.key for c in report.checks) == LIVE_PREFLIGHT_CHECK_KEYS
    assert len(report.checks) == 8
    assert all(c.passed for c in report.checks)
    assert all(c.label for c in report.checks)


def test_evaluate_live_preflight_fail_closes_demo_gate_and_parity_and_min_lot_override() -> None:
    base_kwargs = dict(
        deployment_id="dep-1",
        target_account_ref="mt5-real-01",
        target_broker_symbol="XAUUSD.pro",
        account_connected=True,
        heartbeat_age_seconds=12,
        account_trade_mode="real",
        order_execution_enabled=True,
        allow_real_execution=True,
        broker_symbol_available=True,
        required_warmup_bars=50,
        available_bars=120,
        htf_warmup_ready=True,
        promotion_readiness_passed=True,
        demo_trades_count=10,
        min_paper_trades=10,
        has_unresolved_mismatch=False,
        demo_orders_queued=10,
        allow_min_lot_floor_override=False,
        kill_switch_active=False,
    )

    # baseline is None -> fail closed
    r_no_base = evaluate_live_preflight(
        **base_kwargs,
        parity_report=_ready_parity(status="in_sync", baseline=None),
    )
    assert r_no_base.ready is False
    assert not {c.key: c for c in r_no_base.checks}["demo_gate_and_parity_passed"].passed

    # insufficient sample -> fail closed
    r_small = evaluate_live_preflight(
        **base_kwargs,
        parity_report=_ready_parity(
            status="in_sync", sufficient_sample=False, baseline=_baseline()
        ),
    )
    assert r_small.ready is False
    assert not {c.key: c for c in r_small.checks}["demo_gate_and_parity_passed"].passed

    # zero orders queued -> fail closed
    kw_zero = dict(base_kwargs, demo_orders_queued=0)
    r_zero = evaluate_live_preflight(
        **kw_zero,
        parity_report=_ready_parity(status="in_sync", baseline=_baseline()),
    )
    assert r_zero.ready is False
    assert not {c.key: c for c in r_zero.checks}["demo_gate_and_parity_passed"].passed

    # high_drift -> fail closed
    r_drift = evaluate_live_preflight(
        **base_kwargs,
        parity_report=_ready_parity(status="high_drift", baseline=_baseline()),
    )
    assert r_drift.ready is False
    assert not {c.key: c for c in r_drift.checks}["demo_gate_and_parity_passed"].passed

    # allow_min_lot_floor_override=True on real -> fail closed
    kw_override = dict(base_kwargs, allow_min_lot_floor_override=True)
    r_override = evaluate_live_preflight(
        **kw_override,
        parity_report=_ready_parity(status="in_sync", baseline=_baseline()),
    )
    assert r_override.ready is False
    assert any(
        "min_lot" in r.lower() or "override" in r.lower() for r in r_override.blocking_reasons
    )

    # unpriced_closures_count surfaced on ParityDriftReport
    parity = compute_parity_drift(
        deployment_id="dep-1",
        baseline_backtest_run_id="bt-1",
        baseline=_baseline(),
        trades=[DemoTradeSample(net_pnl_usd=Decimal("50.00"), r_multiple=Decimal("1.0"))],
        orders_queued=2,
        orders_filled=2,
        min_sample_trades=10,
        unpriced_closures_count=3,
    )
    assert parity.unpriced_closures_count == 3
    assert parity.sufficient_sample is False


def test_evaluate_live_preflight_blocks_demo_mode_and_locked_ea() -> None:
    report = evaluate_live_preflight(
        deployment_id="dep-1",
        target_account_ref="mt5-demo-01",
        target_broker_symbol="XAUUSD",
        account_connected=True,
        heartbeat_age_seconds=5,
        account_trade_mode="demo",
        order_execution_enabled=True,
        allow_real_execution=False,
        broker_symbol_available=True,
        required_warmup_bars=50,
        available_bars=120,
        htf_warmup_ready=True,
        promotion_readiness_passed=True,
        demo_trades_count=10,
        min_paper_trades=10,
        has_unresolved_mismatch=False,
        parity_report=_ready_parity(status="in_sync", baseline=_baseline()),
        demo_orders_queued=10,
        allow_min_lot_floor_override=False,
        kill_switch_active=False,
    )
    by_key = {c.key: c for c in report.checks}
    assert report.ready is False
    assert by_key["trade_mode_is_real"].passed is False
    assert by_key["ea_real_execution_unlocked"].passed is False


def test_deployment_spec018_fields_and_utc_daily_loss_date() -> None:
    now = datetime(2026, 12, 21, 23, 30, tzinfo=UTC)
    dep = Deployment.create(
        id="dep-1",
        user_id="user-1",
        name="Gold Live",
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_cross",
        symbol="XAUUSD",
        timeframe="H1",
        account_ref="mt5-demo-01",
        mode_target=DeploymentMode.BROKER_DEMO,
        now=now,
    )
    assert dep.source_demo_account_ref is None
    assert dep.requires_manual_resume is False
    assert dep.live_disclaimer_version is None
    assert dep.live_disclaimer_accepted_at is None
    assert dep.live_max_consecutive_losses is None
    assert dep.pending_settlements == ()
    assert dep.settled_position_tickets == ()
    assert dep.daily_loss_date == "2026-12-21"

    ps = PendingSettlement(
        position_ticket=9001,
        initial_sl=Decimal("2600.00"),
        initial_risk_dist=Decimal("10.00"),
        entry_price=Decimal("2610.00"),
        volume_lots=Decimal("0.10"),
        tick_value=Decimal("1.00"),
        tick_size=Decimal("0.01"),
        side="BUY",
        symbol="XAUUSD",
        closed_detected_at=now,
    )
    assert ps.position_ticket == 9001

    demo_m = DemoMandate(
        max_daily_loss_usd=Decimal("500.00"),
        max_position_lots=Decimal("1.00"),
        max_open_positions=2,
        max_consecutive_losses=3,
    )
    dep_demo = dep.start_broker_demo(demo_m, now)
    assert dep_demo.status.value == "demo_running"
