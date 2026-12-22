from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
from execution_service.application.use_cases.coordinator import (
    CreateDeployment,
    PromoteToLive,
    StartPaper,
    TriggerKillSwitch,
)
from execution_service.domain.errors import AccountModeMismatch
from execution_service.domain.models import AccountInfo, BrokerPlacementResult
from trading_shared.audit import AuditEventDraft


class SpyAuditRecorder:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


class BrokenAuditRecorder:
    async def record(self, event: AuditEventDraft) -> None:
        raise RuntimeError("audit service exploded")


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current


class FakeIds:
    def __init__(self) -> None:
        self.seq = 0

    def new_id(self) -> str:
        self.seq += 1
        return f"id-{self.seq}"


class StubStrategies:
    async def resolve_version(self, user_id, strategy_id, version_id):
        return {
            "id": version_id or "v1",
            "strategy_id": strategy_id,
            "template_key": "ema_atr_trend",
            "params": {},
        }

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        return []


class StubBroker:
    def __init__(self, trade_mode="demo"):
        self.trade_mode = trade_mode

    async def get_account(self, user_id, account_ref):
        return AccountInfo(
            account_ref=account_ref,
            trade_mode=self.trade_mode,
            margin_mode="hedging",
            balance=Decimal("5000"),
            equity=Decimal("5000"),
            status="connected",
        )

    async def arm_account(self, user_id, account_ref, armed):
        pass

    async def close_position(self, **kwargs):
        return BrokerPlacementResult(
            command_id="cmd-1",
            broker_command_id="bc-1",
            position_ticket=1,
            fill_price=Decimal("1.1"),
            status="ACKED_DONE",
        )


async def test_promote_mandate_halt_and_resume_emit_audit_and_halt_never_blocks():
    store = InMemoryExecutionStore()
    clock = FakeClock()
    ids = FakeIds()
    audit = SpyAuditRecorder()

    dep = await CreateDeployment(store, StubStrategies(), clock, ids).execute(
        user_id="trader-1",
        name="Trend",
        strategy_id="strat-1",
        strategy_version_id="v1",
        symbol="EURUSD",
        timeframe="M15",
        account_ref="12345@Broker",
        min_paper_trades=0,
    )
    dep = await StartPaper(store, clock, ids).execute("trader-1", dep.id)

    promote = PromoteToLive(store, StubBroker("real"), clock, ids, audit=audit)
    # Denied promotion (wrong trade mode on demo target)
    with pytest.raises(AccountModeMismatch):
        await promote.execute(
            user_id="trader-1",
            deployment_id=dep.id,
            expected_trade_mode="demo",
            max_daily_loss_usd=Decimal("100"),
            max_position_lots=Decimal("0.10"),
            max_open_positions=2,
            allowed_symbols=["EURUSD"],
            expires_at=clock.now() + timedelta(days=7),
            consent_phrase="LIVE 12345",
        )
    assert audit.events[-1].action == "execution.promote_live"
    assert audit.events[-1].outcome == "denied"

    promote = PromoteToLive(store, StubBroker("demo"), clock, ids, audit=audit)
    # Successful mandate + live promotion (Spec 003 demo target compatibility)
    await promote.execute(
        user_id="trader-1",
        deployment_id=dep.id,
        expected_trade_mode="demo",
        max_daily_loss_usd=Decimal("100"),
        max_position_lots=Decimal("0.10"),
        max_open_positions=2,
        allowed_symbols=["EURUSD"],
        expires_at=clock.now() + timedelta(days=7),
        consent_phrase="LIVE 12345",
    )
    actions = [e.action for e in audit.events[-2:]]
    assert actions == ["execution.mandate_created", "execution.promote_live"]
    assert audit.events[-2].outcome == "success"
    assert audit.events[-1].outcome == "success"

    # KillSwitch halt & resume
    ks = TriggerKillSwitch(store, StubBroker("demo"), clock, ids, audit=audit)
    state, count = await ks.halt("trader-1", "Manual stop")
    assert state.active is True
    assert count == 1
    assert audit.events[-1].action == "execution.halt"
    assert audit.events[-1].outcome == "success"

    resumed = await ks.resume("trader-1")
    assert resumed.active is False
    assert audit.events[-1].action == "execution.resume"
    assert audit.events[-1].outcome == "success"

    # HALT MUST SUCCEED even if AuditRecorder raises
    broken_ks = TriggerKillSwitch(
        store, StubBroker("demo"), clock, ids, audit=BrokenAuditRecorder()
    )
    state2, _ = await broken_ks.halt("trader-1", "Audit sink down")
    assert state2.active is True
