"""Unit tests for Spec 018 step_managed_broker LIVE parity, tick_value fail-close, ACKED_DONE SL, and exposure."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
from execution_service.application.use_cases.demo_step import step_managed_broker
from execution_service.domain.deployment import (
    Deployment,
    DeploymentMode,
    DeploymentStatus,
)
from execution_service.domain.errors import AccountModeMismatch, MandateExpired
from execution_service.domain.mandate import Mandate, build_consent_token_sha256
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    BrokerPlacementResult,
    MarketFeedContext,
    PendingCommandRef,
    QuoteData,
    StrategyIntent,
)
from execution_service.domain.position_manager import PositionManagementState
from execution_service.domain.reconcile import ExpectedPositionView
from execution_service.domain.sizing import RiskConfig, compute_order_volume
from trading_shared.audit import AuditEventDraft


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


class _FakeFeed:
    def __init__(self, ctx: MarketFeedContext) -> None:
        self._ctx = ctx

    async def load_context(
        self, user_id: str, account_ref: str, symbol: str, timeframe: str
    ) -> MarketFeedContext:
        return self._ctx


class _FakeStrategies:
    def __init__(self, intents: list[StrategyIntent]) -> None:
        self._intents = intents

    async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
        return {}

    async def check_promotion_readiness(self, user_id: str, strategy_id: str, version_id: str):
        return {"paper_ready": True}

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        return list(self._intents)


class _FakeBroker:
    def __init__(
        self,
        account: AccountInfo,
        *,
        modify_status: str = "PENDING",
        place_status: str = "PENDING",
    ) -> None:
        self.account = account
        self.modify_status = modify_status
        self.place_status = place_status
        self.armed_calls: list[tuple[str, bool]] = []
        self.placed: list[dict] = []
        self.modified: list[dict] = []

    async def get_account(self, user_id: str, account_ref: str) -> AccountInfo | None:
        return self.account

    async def arm_account(self, user_id: str, account_ref: str, armed: bool) -> None:
        self.armed_calls.append((account_ref, armed))

    async def place_market_order(self, **kwargs) -> BrokerPlacementResult:
        self.placed.append(kwargs)
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="bcmd-open-1",
            position_ticket=5001 if self.place_status == "ACKED_DONE" else None,
            deal_ticket=6001 if self.place_status == "ACKED_DONE" else None,
            fill_price=Decimal("2600.00") if self.place_status == "ACKED_DONE" else None,
            status=self.place_status,
        )

    async def close_position(self, **kwargs) -> BrokerPlacementResult:
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="bcmd-close-1",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=6002,
            fill_price=Decimal("2610.00"),
            status="ACKED_DONE",
        )

    async def modify_sl_tp(self, **kwargs) -> BrokerPlacementResult:
        self.modified.append(kwargs)
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="bcmd-mod-1",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=None,
            fill_price=None,
            status=self.modify_status,
        )

    async def list_open_positions(self, user_id: str, account_ref: str):
        return []


def _bars(now: datetime) -> list[BarData]:
    return [
        BarData(
            time=now - timedelta(hours=i),
            open=Decimal("2600.00"),
            high=Decimal("2605.00"),
            low=Decimal("2595.00"),
            close=Decimal("2600.00"),
        )
        for i in range(15, 0, -1)
    ]


def _quote(now: datetime, *, tick_value: Decimal | None = Decimal("1.00")) -> QuoteData:
    return QuoteData(
        symbol="XAUUSD.pro",
        bid=Decimal("2600.00"),
        ask=Decimal("2600.20"),
        point=Decimal("0.01"),
        volume_min=Decimal("0.01"),
        volume_step=Decimal("0.01"),
        volume_max=Decimal("10.00"),
        tick_time=now,
        tick_size=Decimal("0.01"),
        tick_value=tick_value,
        contract_size=Decimal("100"),
        market_open=True,
    )


def _mandate(
    now: datetime, *, expires_delta: timedelta = timedelta(days=7), max_open: int = 2
) -> Mandate:
    return Mandate(
        id="mand-1",
        user_id="u1",
        deployment_id="dep-1",
        account_ref="real-01",
        expected_trade_mode="real",
        max_daily_loss_usd=Decimal("500.00"),
        max_position_lots=Decimal("1.00"),
        max_open_positions=max_open,
        allowed_symbols=("XAUUSD.PRO", "XAUUSD"),
        expires_at=now + expires_delta,
        consent_token_sha256=build_consent_token_sha256("LIVE real-01"),
        issued_at=now - timedelta(minutes=5),
    )


def _live_dep(now: datetime, *, dep_id: str = "dep-1", mandate_id: str = "mand-1") -> Deployment:
    base = Deployment.create(
        id=dep_id,
        user_id="u1",
        name=f"Live {dep_id}",
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_cross",
        symbol="XAUUSD",
        timeframe="H1",
        account_ref="real-01",
        mode_target=DeploymentMode.BROKER_DEMO,
        broker_symbol="XAUUSD.pro",
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("500"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="risk_usd_fixed",
            risk_usd=Decimal("100.00"),
            be_trigger_r=Decimal("1.0"),
            be_offset_pips=Decimal("10"),
        ),
        now=now,
    )
    return replace(
        base,
        mode=DeploymentMode.LIVE,
        status=DeploymentStatus.LIVE_RUNNING,
        active_mandate_id=mandate_id,
        live_max_consecutive_losses=3,
        allow_min_lot_floor_override=True,  # must be ignored/forced False in LIVE
    )


def test_compute_order_volume_fail_closes_missing_tick_value_when_required() -> None:
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    res = compute_order_volume(
        RiskConfig(sizing_mode="risk_usd_fixed", risk_usd=Decimal("100.00")),
        quote=_quote(now, tick_value=None),
        account_equity=Decimal("5000.00"),
        sl_distance=Decimal("5.00"),
        require_tick_value=True,
    )
    assert res.status == "SKIPPED_INVALID"
    assert res.volume_lots is None


@pytest.mark.asyncio
async def test_live_step_fail_closes_missing_tick_value_and_checks_combined_inflight_exposure() -> (
    None
):
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    dep = _live_dep(now)
    await store.create_deployment(dep)
    await store.save_mandate(_mandate(now, max_open=2))

    # 1. Missing tick_value -> SKIPPED_INVALID, zero broker placements
    broker = _FakeBroker(
        AccountInfo(
            account_ref="real-01",
            trade_mode="real",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=True,
        )
    )
    intent = StrategyIntent(
        intent_id="i1",
        symbol="XAUUSD",
        action="OPEN_MARKET",
        side="BUY",
        volume_lots=Decimal("0.10"),
        sl=None,
        tp=None,
        position_ticket=None,
        reduce_only=False,
        reason="entry",
    )
    await step_managed_broker(
        dep=dep,
        user_id="u1",
        now=now,
        store=store,
        strategies=_FakeStrategies([intent]),
        feed=_FakeFeed(MarketFeedContext(bars=_bars(now), quote=_quote(now, tick_value=None))),
        broker=broker,
        ids=_SeqIds(),
        audit=_CaptureAudit(),
    )
    assert broker.placed == []
    evs = await store.list_events("u1", dep.id)
    assert any(e.event_type == "SKIPPED_INVALID" for e in evs)

    # 2. Sibling LIVE deployment with 1 open + 1 in-flight OPEN_MARKET -> blocks dep-1 (combined=2 >= max_open=2)
    sibling = replace(
        _live_dep(now, dep_id="dep-2"),
        open_positions=(
            ExpectedPositionView(
                position_ticket=7001, symbol="XAUUSD.pro", side="BUY", volume_lots=Decimal("0.10")
            ),
        ),
        pending_commands=(
            PendingCommandRef(
                command_id="c-inflight",
                broker_command_id="bc-inflight",
                symbol="XAUUSD.pro",
                side="BUY",
                volume_lots=Decimal("0.10"),
                action="OPEN_MARKET",
            ),
        ),
    )
    await store.create_deployment(sibling)
    dep_fresh = replace(dep, last_evaluated_bar_time=None)
    await store.save_deployment(dep_fresh)
    await step_managed_broker(
        dep=dep_fresh,
        user_id="u1",
        now=now,
        store=store,
        strategies=_FakeStrategies([intent]),
        feed=_FakeFeed(
            MarketFeedContext(bars=_bars(now), quote=_quote(now, tick_value=Decimal("1.00")))
        ),
        broker=broker,
        ids=_SeqIds(),
        audit=_CaptureAudit(),
    )
    assert broker.placed == []
    evs = await store.list_events("u1", dep.id)
    assert any(e.event_type == "MAX_POSITIONS_BLOCKED" for e in evs)


@pytest.mark.asyncio
async def test_live_step_modify_sl_tp_commits_only_on_acked_done() -> None:
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    ps = PositionManagementState(
        deployment_id="dep-1",
        position_ticket=9001,
        symbol="XAUUSD.pro",
        side="BUY",
        entry_price=Decimal("2600.00"),
        initial_sl=Decimal("2595.00"),
        initial_risk_dist=Decimal("5.00"),
        current_sl=Decimal("2595.00"),
        current_tp=Decimal("2610.00"),
        be_triggered=False,
        updated_at=now - timedelta(hours=2),
    )
    dep = replace(
        _live_dep(now),
        open_positions=(
            ExpectedPositionView(
                position_ticket=9001,
                symbol="XAUUSD.pro",
                side="BUY",
                volume_lots=Decimal("0.10"),
                entry_price=Decimal("2600.00"),
                sl=Decimal("2595.00"),
                tp=Decimal("2610.00"),
            ),
        ),
        position_states=(ps,),
        last_evaluated_bar_time=now - timedelta(hours=1),
    )
    await store.create_deployment(dep)
    await store.save_mandate(_mandate(now))

    # High favorable bar triggers BE (entry + 10 pips = 2600.10)
    favorable_quote = replace(_quote(now), bid=Decimal("2606.00"), ask=Decimal("2606.20"))
    broker = _FakeBroker(
        AccountInfo(
            account_ref="real-01",
            trade_mode="real",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=True,
        ),
        modify_status="PENDING",
    )
    updated, _, _ = await step_managed_broker(
        dep=dep,
        user_id="u1",
        now=now,
        store=store,
        strategies=_FakeStrategies([]),
        feed=_FakeFeed(MarketFeedContext(bars=_bars(now), quote=favorable_quote)),
        broker=broker,
        ids=_SeqIds(),
        audit=_CaptureAudit(),
    )
    assert len(broker.modified) == 1
    # PENDING -> MUST NOT commit current_sl or be_triggered yet!
    assert updated.position_states[0].current_sl == Decimal("2595.00")
    assert updated.position_states[0].be_triggered is False
    assert updated.position_states[0].last_modify_command_id is not None
    assert any(pc.action == "MODIFY_SL_TP" for pc in updated.pending_commands)


@pytest.mark.asyncio
async def test_live_mode_violation_and_breach_pause_siblings_and_disarm() -> None:
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    dep = _live_dep(now, dep_id="dep-1")
    sibling = _live_dep(now, dep_id="dep-2")
    await store.create_deployment(dep)
    await store.create_deployment(sibling)
    await store.save_mandate(_mandate(now))
    audit = _CaptureAudit()

    # Demo account when LIVE expects real -> AccountModeMismatch + disarm + sibling pause
    broker_wrong = _FakeBroker(
        AccountInfo(
            account_ref="real-01",
            trade_mode="demo",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=True,
        )
    )
    with pytest.raises(AccountModeMismatch):
        await step_managed_broker(
            dep=dep,
            user_id="u1",
            now=now,
            store=store,
            strategies=_FakeStrategies([]),
            feed=_FakeFeed(MarketFeedContext(bars=_bars(now), quote=_quote(now))),
            broker=broker_wrong,
            ids=_SeqIds(),
            audit=audit,
        )
    assert ("real-01", False) in broker_wrong.armed_calls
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
    assert any(e.action == "execution.live_mode_violation" for e in audit.events)

    # Expired mandate -> MandateExpired + requires_manual_resume
    dep3 = _live_dep(now, dep_id="dep-3", mandate_id="mand-exp")
    await store.create_deployment(dep3)
    await store.save_mandate(
        replace(
            _mandate(now, expires_delta=timedelta(minutes=-1)), id="mand-exp", deployment_id="dep-3"
        )
    )
    broker_ok = _FakeBroker(
        AccountInfo(
            account_ref="real-01",
            trade_mode="real",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=True,
        )
    )
    with pytest.raises(MandateExpired):
        await step_managed_broker(
            dep=dep3,
            user_id="u1",
            now=now,
            store=store,
            strategies=_FakeStrategies([]),
            feed=_FakeFeed(MarketFeedContext(bars=_bars(now), quote=_quote(now))),
            broker=broker_ok,
            ids=_SeqIds(),
            audit=audit,
        )
    d3 = await store.get_deployment("u1", "dep-3")
    assert (
        d3 is not None
        and d3.status == DeploymentStatus.PAUSED
        and d3.requires_manual_resume is True
    )
    assert any(e.action == "execution.live_circuit_breaker_paused" for e in audit.events)
