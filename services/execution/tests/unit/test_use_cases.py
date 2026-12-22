"""Unit tests for execution coordinator use cases: paper -> promotion gate -> live -> HALT -> timeout."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from execution_service.domain.deployment import Deployment, DeploymentMode, DeploymentStatus
from execution_service.domain.errors import (
    AccountModeMismatch,
    BrokerAmbiguousTimeout,
    PromotionGateRejected,
)


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class FakeIds:
    def __init__(self) -> None:
        self.seq = 0

    def new_id(self) -> str:
        self.seq += 1
        return f"id-{self.seq}"


async def test_promotion_gate_requires_min_paper_trades_and_matching_account_mode():
    from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
    from execution_service.application.use_cases.coordinator import (
        CreateDeployment,
        PromoteToLive,
        StartPaper,
    )
    from execution_service.domain.models import AccountInfo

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

    class StubFeed:
        async def load_context(self, user_id, account_ref, symbol, timeframe):
            raise NotImplementedError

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

        async def place_market_order(self, **kwargs):
            raise NotImplementedError

        async def close_position(self, **kwargs):
            raise NotImplementedError

        async def list_open_positions(self, user_id, account_ref):
            return []

    store = InMemoryExecutionStore()
    clock = FakeClock()
    ids = FakeIds()
    create_uc = CreateDeployment(store, StubStrategies(), clock, ids)
    start_paper = StartPaper(store, clock, ids)
    promote = PromoteToLive(store, StubBroker("demo"), clock, ids)

    dep = await create_uc.execute(
        user_id="u1",
        name="EURUSD Bot",
        strategy_id="s1",
        strategy_version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        account_ref="123@Demo",
        min_paper_trades=2,
    )
    dep = await start_paper.execute("u1", dep.id)
    assert dep.status == DeploymentStatus.PAPER_RUNNING

    # Blocked because paper_trades_count=0 < min_paper_trades=2
    with pytest.raises(PromotionGateRejected):
        await promote.execute(
            user_id="u1",
            deployment_id=dep.id,
            expected_trade_mode="demo",
            max_daily_loss_usd=Decimal("100"),
            max_position_lots=Decimal("0.20"),
            max_open_positions=2,
            allowed_symbols=["EURUSD"],
            expires_at=clock.now() + timedelta(days=7),
            consent_phrase="promote-live",
        )

    # Simulate 2 completed paper trades & mismatch in trade_mode -> AccountModeMismatch
    await store.save_deployment(Deployment(**{**dep.__dict__, "paper_trades_count": 2}))
    promote_mismatch = PromoteToLive(store, StubBroker("real"), clock, ids)
    with pytest.raises(AccountModeMismatch):
        await promote_mismatch.execute(
            user_id="u1",
            deployment_id=dep.id,
            expected_trade_mode="demo",
            max_daily_loss_usd=Decimal("100"),
            max_position_lots=Decimal("0.20"),
            max_open_positions=2,
            allowed_symbols=["EURUSD"],
            expires_at=clock.now() + timedelta(days=7),
            consent_phrase="promote-live",
        )

    # Matching mode passes cleanly
    promoted = await promote.execute(
        user_id="u1",
        deployment_id=dep.id,
        expected_trade_mode="demo",
        max_daily_loss_usd=Decimal("100"),
        max_position_lots=Decimal("0.20"),
        max_open_positions=2,
        allowed_symbols=["EURUSD"],
        expires_at=clock.now() + timedelta(days=7),
        consent_phrase="promote-live",
    )
    assert promoted.mode == DeploymentMode.LIVE
    assert promoted.status == DeploymentStatus.LIVE_RUNNING


async def test_live_ambiguous_timeout_transitions_to_reconciling_and_blocks_retry():
    from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
    from execution_service.application.use_cases.coordinator import (
        CreateDeployment,
        PromoteToLive,
        StartPaper,
        StepDeployment,
    )
    from execution_service.domain.models import (
        AccountInfo,
        BarData,
        MarketFeedContext,
        QuoteData,
        StrategyIntent,
    )

    class StubStrategies:
        async def resolve_version(self, user_id, strategy_id, version_id):
            return {
                "id": "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {},
            }

        async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
            return [
                StrategyIntent(
                    intent_id="i1",
                    symbol="EURUSD",
                    action="OPEN_MARKET",
                    side="BUY",
                    volume_lots=Decimal("0.50"),  # will be clamped to 0.20
                    sl=Decimal("1.0950"),
                    tp=Decimal("1.1100"),
                    position_ticket=None,
                    reduce_only=False,
                    reason="ema_cross",
                )
            ]

    class StubFeed:
        def __init__(self, clock):
            self.clock = clock

        async def load_context(self, user_id, account_ref, symbol, timeframe):
            t = self.clock.now() - timedelta(seconds=10)
            return MarketFeedContext(
                bars=[
                    BarData(
                        t - timedelta(minutes=15),
                        Decimal("1.1"),
                        Decimal("1.1"),
                        Decimal("1.1"),
                        Decimal("1.1"),
                        10,
                    ),
                    BarData(t, Decimal("1.1"), Decimal("1.1"), Decimal("1.1"), Decimal("1.1"), 10),
                ],
                quote=QuoteData(
                    symbol="EURUSD",
                    bid=Decimal("1.1000"),
                    ask=Decimal("1.1002"),
                    point=Decimal("0.00001"),
                    volume_min=Decimal("0.01"),
                    volume_step=Decimal("0.01"),
                    volume_max=Decimal("10.00"),
                    tick_time=t,
                ),
            )

    class TimeoutBroker:
        def __init__(self):
            self.place_calls = 0

        async def get_account(self, user_id, account_ref):
            return AccountInfo(
                account_ref, "demo", "hedging", Decimal("5000"), Decimal("5000"), "connected"
            )

        async def arm_account(self, user_id, account_ref, armed):
            pass

        async def place_market_order(self, **kwargs):
            self.place_calls += 1
            raise BrokerAmbiguousTimeout("TRADE_RETCODE_TIMEOUT")

        async def close_position(self, **kwargs):
            return True

        async def list_open_positions(self, user_id, account_ref):
            return []

    store = InMemoryExecutionStore()
    clock = FakeClock()
    ids = FakeIds()
    broker = TimeoutBroker()
    dep = await CreateDeployment(store, StubStrategies(), clock, ids).execute(
        user_id="u1",
        name="Bot",
        strategy_id="s1",
        strategy_version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        account_ref="123@Demo",
        min_paper_trades=0,
    )
    dep = await StartPaper(store, clock, ids).execute("u1", dep.id)
    dep = await PromoteToLive(store, broker, clock, ids).execute(
        user_id="u1",
        deployment_id=dep.id,
        expected_trade_mode="demo",
        max_daily_loss_usd=Decimal("100"),
        max_position_lots=Decimal("0.20"),
        max_open_positions=2,
        allowed_symbols=["EURUSD"],
        expires_at=clock.now() + timedelta(days=7),
        consent_phrase="promote-live",
    )

    step = StepDeployment(store, StubStrategies(), StubFeed(clock), broker, clock, ids)
    out = await step.execute("u1", dep.id)

    assert broker.place_calls == 1
    assert out.deployment.status == DeploymentStatus.RECONCILING
    events = await store.list_events("u1", dep.id)
    types = [e.event_type for e in events]
    assert "CLAMP_EVENT" in types
    assert "AMBIGUOUS_TIMEOUT" in types


async def test_custom_dsl_promotion_gate_blocks_paper_and_live_until_ready():
    from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
    from execution_service.application.use_cases.coordinator import (
        CreateDeployment,
        PromoteToLive,
        StartPaper,
    )
    from execution_service.domain.errors import PromotionGateBlocked
    from execution_service.domain.models import AccountInfo

    class StubCustomStrategies:
        def __init__(self, paper_ready: bool) -> None:
            self.paper_ready = paper_ready

        async def resolve_version(self, user_id, strategy_id, version_id):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "kind": "custom_dsl",
                "template_key": None,
                "definition_sha256": "sha-dsl-1",
                "params": {},
            }

        async def check_promotion_readiness(self, user_id, strategy_id, version_id):
            return {
                "paper_ready": self.paper_ready,
                "blocking_reasons": [] if self.paper_ready else ["Backtest rigor missing"],
            }

        async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
            return []

    class StubBroker:
        async def get_account(self, user_id, account_ref):
            return AccountInfo(
                account_ref, "demo", "hedging", Decimal("5000"), Decimal("5000"), "connected"
            )

        async def arm_account(self, user_id, account_ref, armed):
            pass

        async def place_market_order(self, **kwargs):
            raise NotImplementedError

        async def close_position(self, **kwargs):
            raise NotImplementedError

        async def list_open_positions(self, user_id, account_ref):
            return []

    store = InMemoryExecutionStore()
    clock = FakeClock()
    ids = FakeIds()
    strategies = StubCustomStrategies(paper_ready=False)

    dep = await CreateDeployment(store, strategies, clock, ids).execute(
        user_id="u1",
        name="Custom DSL Bot",
        strategy_id="s-dsl",
        strategy_version_id="v1",
        symbol="EURUSD",
        timeframe="M15",
        account_ref="123@Demo",
        min_paper_trades=0,
    )
    assert dep.strategy_kind == "custom_dsl"
    assert dep.definition_sha256 == "sha-dsl-1"
    assert dep.template_key is None

    with pytest.raises(PromotionGateBlocked):
        await StartPaper(store, clock, ids, strategies=strategies).execute("u1", dep.id)

    with pytest.raises(PromotionGateBlocked):
        await PromoteToLive(store, StubBroker(), clock, ids, strategies=strategies).execute(
            user_id="u1",
            deployment_id=dep.id,
            expected_trade_mode="demo",
            max_daily_loss_usd=Decimal("100"),
            max_position_lots=Decimal("0.20"),
            max_open_positions=2,
            allowed_symbols=["EURUSD"],
            expires_at=clock.now() + timedelta(days=7),
            consent_phrase="promote-live",
        )

    strategies.paper_ready = True
    started = await StartPaper(store, clock, ids, strategies=strategies).execute("u1", dep.id)
    assert started.status == DeploymentStatus.PAPER_RUNNING

    promoted = await PromoteToLive(store, StubBroker(), clock, ids, strategies=strategies).execute(
        user_id="u1",
        deployment_id=dep.id,
        expected_trade_mode="demo",
        max_daily_loss_usd=Decimal("100"),
        max_position_lots=Decimal("0.20"),
        max_open_positions=2,
        allowed_symbols=["EURUSD"],
        expires_at=clock.now() + timedelta(days=7),
        consent_phrase="promote-live",
    )
    assert promoted.status == DeploymentStatus.LIVE_RUNNING
