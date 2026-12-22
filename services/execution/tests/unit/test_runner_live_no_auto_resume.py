"""Unit tests for ExecutionRunnerLoop LIVE no-auto-resume and magic-scoped HALT."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from execution_service.adapters.outbound.memory_repositories import (
    InMemoryExecutionStore,
    InMemoryLeaseRepository,
)
from execution_service.application.use_cases.coordinator import (
    ReconcileDeployment,
    StepDeployment,
    TriggerKillSwitch,
)
from execution_service.application.use_cases.runner import ExecutionRunnerLoop
from execution_service.domain.deployment import Deployment, DeploymentMode, DeploymentStatus
from execution_service.domain.mandate import Mandate, build_consent_token_sha256
from execution_service.domain.models import (
    AccountInfo,
    BrokerPlacementResult,
)
from execution_service.domain.reconcile import ExpectedPositionView
from trading_shared.audit import AuditEventDraft


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self) -> str:
        self._n += 1
        return f"id-{self._n}"


class _CaptureAudit:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


class _ExplodingBroker:
    def __init__(self) -> None:
        self.armed_calls: list[tuple[str, bool]] = []
        self.closed_calls: list[dict] = []

    async def get_account(self, user_id: str, account_ref: str) -> AccountInfo | None:
        return AccountInfo(
            account_ref=account_ref,
            trade_mode="real",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=True,
        )

    async def arm_account(self, user_id: str, account_ref: str, armed: bool) -> None:
        self.armed_calls.append((account_ref, armed))

    async def place_market_order(self, **kwargs):
        raise RuntimeError("boom")

    async def close_position(self, **kwargs) -> BrokerPlacementResult:
        self.closed_calls.append(kwargs)
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="bc-close",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=100,
            fill_price=Decimal("2600.00"),
            status="ACKED_DONE",
        )

    async def list_open_positions(self, user_id: str, account_ref: str):
        return []


class _ExplodingFeed:
    async def load_context(self, user_id, account_ref, symbol, timeframe):
        raise RuntimeError("unexpected feed crash")


class _EmptyStrategies:
    async def resolve_version(self, user_id, strategy_id, version_id):
        return {}

    async def check_promotion_readiness(self, user_id, strategy_id, version_id):
        return {"paper_ready": True}

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        return []


def _live_dep(now: datetime, dep_id: str = "dep-live") -> Deployment:
    base = Deployment.create(
        id=dep_id,
        user_id="u1",
        name=dep_id,
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_cross",
        symbol="XAUUSD",
        timeframe="H1",
        account_ref="real-01",
        mode_target=DeploymentMode.BROKER_DEMO,
        broker_symbol="XAUUSD.pro",
        now=now,
    )
    return replace(
        base,
        mode=DeploymentMode.LIVE,
        status=DeploymentStatus.LIVE_RUNNING,
        active_mandate_id="mand-1",
    )


@pytest.mark.asyncio
async def test_runner_pauses_live_and_siblings_on_unhandled_exception_and_never_auto_resumes() -> (
    None
):
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    dep = _live_dep(now, "dep-1")
    sibling = _live_dep(now, "dep-2")
    await store.create_deployment(dep)
    await store.create_deployment(sibling)
    await store.save_mandate(
        Mandate(
            id="mand-1",
            user_id="u1",
            deployment_id="dep-1",
            account_ref="real-01",
            expected_trade_mode="real",
            max_daily_loss_usd=Decimal("500.00"),
            max_position_lots=Decimal("1.00"),
            max_open_positions=2,
            allowed_symbols=("XAUUSD.PRO",),
            expires_at=now + timedelta(days=7),
            consent_token_sha256=build_consent_token_sha256("LIVE real-01"),
            issued_at=now - timedelta(minutes=1),
        )
    )
    broker = _ExplodingBroker()
    audit = _CaptureAudit()
    clock = _FakeClock(now)
    ids = _SeqIds()
    step_uc = StepDeployment(
        store, _EmptyStrategies(), _ExplodingFeed(), broker, clock, ids, audit=audit
    )
    reconcile_uc = ReconcileDeployment(store, broker, clock, ids)
    runner = ExecutionRunnerLoop(
        store=store,
        leases=InMemoryLeaseRepository(),
        step_deployment=step_uc,
        reconcile_deployment=reconcile_uc,
        broker=broker,
        clock=clock,
        ids=ids,
        audit=audit,
    )

    stepped = await runner.run_once()
    assert stepped == 0
    assert ("real-01", False) in broker.armed_calls

    d1 = await store.get_deployment("u1", "dep-1")
    d2 = await store.get_deployment("u1", "dep-2")
    assert (
        d1 is not None
        and d1.status == DeploymentStatus.PAUSED
        and d1.requires_manual_resume is True
    )
    assert (
        d2 is not None
        and d2.status == DeploymentStatus.PAUSED
        and d2.requires_manual_resume is True
    )
    assert any(e.action == "execution.live_circuit_breaker_paused" for e in audit.events)

    # Subsequent tick even after cooldown MUST NOT auto-resume
    stepped2 = await runner.run_once()
    assert stepped2 == 0
    d1_after = await store.get_deployment("u1", "dep-1")
    assert d1_after is not None and d1_after.status == DeploymentStatus.PAUSED


@pytest.mark.asyncio
async def test_halt_closes_live_positions_with_magic_scoping_and_requires_manual_resume() -> None:
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    dep = replace(
        _live_dep(now, "dep-halt"),
        open_positions=(
            ExpectedPositionView(
                position_ticket=8001,
                symbol="XAUUSD.pro",
                side="BUY",
                volume_lots=Decimal("0.10"),
            ),
        ),
    )
    await store.create_deployment(dep)
    broker = _ExplodingBroker()
    ks_uc = TriggerKillSwitch(store, broker, _FakeClock(now), _SeqIds(), audit=_CaptureAudit())

    ks, count = await ks_uc.halt("u1", "emergency test")
    assert ks.active is True
    assert count == 1
    assert len(broker.closed_calls) == 1
    assert broker.closed_calls[0]["magic"] == dep.magic_number
    assert broker.closed_calls[0]["position_ticket"] == 8001

    d_after = await store.get_deployment("u1", "dep-halt")
    assert d_after is not None
    assert d_after.status == DeploymentStatus.HALTED
    assert d_after.requires_manual_resume is True
