"""Unit tests for ExecutionRunnerLoop, lease locking, continuous SL parity, guards, and daily-loss pause."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from execution_service.adapters.outbound.memory_repositories import (
    InMemoryExecutionStore,
    InMemoryLeaseRepository,
)
from execution_service.application.use_cases.coordinator import (
    ReconcileDeployment,
    StepDeployment,
)
from execution_service.application.use_cases.runner import ExecutionRunnerLoop
from execution_service.domain.deployment import (
    DemoMandate,
    Deployment,
    DeploymentMode,
    DeploymentStatus,
)
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    BrokerPlacementResult,
    MarketFeedContext,
    QuoteData,
    StrategyIntent,
)
from execution_service.domain.reconcile import BrokerPositionView
from execution_service.domain.sizing import ExecutionGuards, RiskConfig
from trading_shared.audit import AuditEventDraft


class _Clock:
    def __init__(self, now: datetime | None = None) -> None:
        self.current = now or datetime(2026, 6, 8, 12, 0, tzinfo=UTC)  # Monday

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class _Ids:
    def __init__(self) -> None:
        self.seq = 0

    def new_id(self) -> str:
        self.seq += 1
        return f"id-{self.seq}"


class _AuditSpy:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


class _RunnerStrategies:
    def __init__(self) -> None:
        self.eval_calls = 0

    async def resolve_version(self, user_id, strategy_id, version_id):
        return {"id": "v1", "strategy_id": strategy_id, "params": {}}

    async def check_promotion_readiness(self, user_id, strategy_id, version_id):
        return {"paper_ready": True, "blocking_reasons": []}

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        self.eval_calls += 1
        if open_positions:
            return []
        return [
            StrategyIntent(
                intent_id="sig-buy",
                symbol=symbol,
                action="OPEN_MARKET",
                side="BUY",
                volume_lots=Decimal("0.10"),
                sl=None,
                tp=None,
                position_ticket=None,
                reduce_only=False,
                reason="entry",
            )
        ]


class _RunnerFeed:
    def __init__(self, clock: _Clock, *, spread: str = "0.00012", bid: str = "1.10000") -> None:
        self.clock = clock
        self.spread = Decimal(spread)
        self.bid = Decimal(bid)
        self.market_open = True
        self.bar_time = datetime(2026, 6, 8, 11, 0, tzinfo=UTC)

    async def load_context(self, user_id, account_ref, symbol, timeframe):
        bars = [
            BarData(
                time=self.bar_time - timedelta(hours=15 - i),
                open=Decimal("1.09950"),
                high=Decimal("1.10100"),
                low=Decimal("1.09900"),
                close=Decimal("1.10000"),
                volume=100,
            )
            for i in range(15)
        ]
        bars.append(
            BarData(
                time=self.bar_time,
                open=Decimal("1.09950"),
                high=Decimal("1.10100"),
                low=Decimal("1.09900"),
                close=Decimal("1.10000"),
                volume=120,
            )
        )
        return MarketFeedContext(
            bars=bars,
            quote=QuoteData(
                symbol=symbol,
                bid=self.bid,
                ask=self.bid + self.spread,
                point=Decimal("0.00001"),
                volume_min=Decimal("0.01"),
                volume_step=Decimal("0.01"),
                volume_max=Decimal("50.00"),
                tick_time=self.clock.now() - timedelta(seconds=2),
                contract_size=Decimal("100000"),
                tick_size=Decimal("0.00001"),
                tick_value=Decimal("1.00"),
                stops_level=5,
                market_open=self.market_open,
            ),
        )


class _RunnerBroker:
    def __init__(self, *, trade_mode: str = "demo", equity: str = "5000.00") -> None:
        self.trade_mode = trade_mode
        self.equity = Decimal(equity)
        self.open_orders: list[dict] = []
        self.modify_orders: list[dict] = []
        self.positions: list[BrokerPositionView] = []
        self.cmd_statuses: dict[str, BrokerPlacementResult] = {}

    async def get_account(self, user_id, account_ref):
        return AccountInfo(
            account_ref=account_ref,
            trade_mode=self.trade_mode,
            margin_mode="hedging",
            balance=self.equity,
            equity=self.equity,
            status="connected",
            order_execution_enabled=True,
            last_heartbeat_at=datetime(2026, 6, 8, 12, 0, tzinfo=UTC),
        )

    async def arm_account(self, user_id, account_ref, armed):
        pass

    async def place_market_order(self, **kwargs):
        self.open_orders.append(kwargs)
        ticket = 700 + len(self.open_orders)
        self.positions.append(
            BrokerPositionView(
                ticket=ticket,
                symbol=kwargs["symbol"],
                side=kwargs["side"],
                volume_lots=kwargs["volume_lots"],
                open_price=Decimal("1.10012"),
                sl=kwargs["sl"],
                tp=kwargs["tp"],
                magic=kwargs.get("magic", 3001),
            )
        )
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id=f"b-{ticket}",
            position_ticket=ticket,
            deal_ticket=ticket + 1000,
            fill_price=Decimal("1.10012"),
            status="ACKED_DONE",
        )

    async def close_position(self, **kwargs):
        self.positions = [p for p in self.positions if p.ticket != kwargs["position_ticket"]]
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="b-close",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=9999,
            fill_price=Decimal("1.10100"),
            status="ACKED_DONE",
        )

    async def modify_sl_tp(self, **kwargs):
        self.modify_orders.append(kwargs)
        for idx, p in enumerate(self.positions):
            if p.ticket == kwargs["position_ticket"]:
                self.positions[idx] = BrokerPositionView(
                    ticket=p.ticket,
                    symbol=p.symbol,
                    side=p.side,
                    volume_lots=p.volume_lots,
                    open_price=p.open_price,
                    sl=kwargs["sl"],
                    tp=kwargs["tp"],
                    magic=p.magic,
                )
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id=f"b-mod-{len(self.modify_orders)}",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=None,
            fill_price=None,
            status="ACKED_DONE",
        )

    async def get_command(self, user_id, command_ref):
        return self.cmd_statuses.get(command_ref)

    async def list_open_positions(self, user_id, account_ref, *, magic=None):
        if magic is None:
            return list(self.positions)
        return [p for p in self.positions if p.magic == magic]


def _make_demo_dep(clock: _Clock, *, dep_id: str = "dep-1") -> Deployment:
    dep = Deployment.create(
        id=dep_id,
        user_id="u1",
        name="Auto Demo Bot",
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_atr_trend",
        symbol="EURUSD",
        timeframe="H1",
        account_ref="123@Demo",
        now=clock.now(),
        mode_target=DeploymentMode.BROKER_DEMO,
        risk_config=RiskConfig(
            sl_mode="atr_multiple",
            sl_atr_mult=Decimal("1.5"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="risk_pct_equity",
            risk_pct=Decimal("1.0"),
            be_trigger_r=Decimal("1.5"),
            be_offset_pips=Decimal("1"),
            trail_mode="atr",
            trail_atr_mult=Decimal("1.0"),
        ),
        execution_guards=ExecutionGuards(max_spread_to_sl_ratio=Decimal("0.15")),
    )
    return dep.start_broker_demo(
        DemoMandate(
            max_daily_loss_usd=Decimal("100.00"),
            max_position_lots=Decimal("2.00"),
            max_open_positions=2,
            max_consecutive_losses=3,
            auto_pause_on_breach=True,
        ),
        clock.now(),
    )


async def test_runner_lease_and_no_duplicate_entry_with_continuous_be_trailing():
    store = InMemoryExecutionStore()
    leases = InMemoryLeaseRepository()
    clock = _Clock()
    ids = _Ids()
    audit = _AuditSpy()
    strategies = _RunnerStrategies()
    feed = _RunnerFeed(clock, bid="1.10000", spread="0.00012")
    broker = _RunnerBroker()

    dep = _make_demo_dep(clock)
    await store.create_deployment(dep)

    step = StepDeployment(store, strategies, feed, broker, clock, ids, audit=audit)
    reconcile = ReconcileDeployment(store, broker, clock, ids)

    # Another worker holding the lease prevents execution
    assert await leases.try_acquire(f"dep:{dep.id}", "other-worker", 25, clock.now()) is True
    loop = ExecutionRunnerLoop(
        store=store,
        leases=leases,
        step_deployment=step,
        reconcile_deployment=reconcile,
        broker=broker,
        clock=clock,
        ids=ids,
        audit=audit,
        owner_id="worker-1",
    )
    await loop.run_once()
    assert len(broker.open_orders) == 0

    # Release lease -> worker-1 enters once on closed bar
    await leases.release(f"dep:{dep.id}", "other-worker")
    await loop.run_once()
    assert len(broker.open_orders) == 1
    assert strategies.eval_calls == 1
    # Sizing check: ATR=0.00200, SL=1.5*0.00200=0.00300 (300 ticks * $1 = $300/lot),
    # 1% of $5000 = $50 -> 50 / 300 = 0.16 lots
    assert broker.open_orders[0]["volume_lots"] == Decimal("0.16")
    assert any(e.action == "execution.demo_order_queued" for e in audit.events)

    # Tick 2 on same bar -> NO re-evaluation or duplicate order; price moves +1.6R -> BE triggers
    clock.advance(10)
    feed.bid = Decimal("1.10550")  # entry=1.10012, SL_dist=0.00300 -> +0.00538 > 1.5R (0.00450)
    await loop.run_once()
    assert len(broker.open_orders) == 1
    assert strategies.eval_calls == 1  # NOT re-evaluated on same bar!
    assert len(broker.modify_orders) == 1
    assert any(e.action == "execution.demo_sl_modified" for e in audit.events)


async def test_runner_spread_guard_and_weekend_skip_do_not_trip_breaker():
    store = InMemoryExecutionStore()
    leases = InMemoryLeaseRepository()
    clock = _Clock(datetime(2026, 6, 8, 12, 0, tzinfo=UTC))
    ids = _Ids()
    strategies = _RunnerStrategies()
    # Wide spread (1.10000 -> 1.10100 = 10 pips on ~30 pip SL -> 0.33 > 0.15)
    feed = _RunnerFeed(clock, spread="0.00100", bid="1.10000")
    broker = _RunnerBroker()

    dep = _make_demo_dep(clock)
    await store.create_deployment(dep)

    step = StepDeployment(store, strategies, feed, broker, clock, ids)
    reconcile = ReconcileDeployment(store, broker, clock, ids)
    loop = ExecutionRunnerLoop(
        store=store,
        leases=leases,
        step_deployment=step,
        reconcile_deployment=reconcile,
        broker=broker,
        clock=clock,
        ids=ids,
        owner_id="worker-1",
    )
    await loop.run_once()
    assert len(broker.open_orders) == 0
    events = await store.list_events("u1", dep.id)
    assert any(e.event_type == "GUARD_BLOCKED" for e in events)

    # Weekend closure skips cleanly without tripping circuit breaker
    clock.current = datetime(2026, 6, 6, 15, 0, tzinfo=UTC)  # Saturday
    feed.market_open = False
    await loop.run_once()
    saved = await store.get_deployment("u1", dep.id)
    assert saved is not None
    assert saved.circuit_breaker.failure_count == 0
    assert saved.status == DeploymentStatus.DEMO_RUNNING


async def test_runner_daily_loss_breach_auto_pauses_and_audits():
    store = InMemoryExecutionStore()
    leases = InMemoryLeaseRepository()
    clock = _Clock()
    ids = _Ids()
    audit = _AuditSpy()
    strategies = _RunnerStrategies()
    feed = _RunnerFeed(clock)
    broker = _RunnerBroker()

    dep = _make_demo_dep(clock)
    # Simulate realized loss already >= max_daily_loss_usd (100.00)
    dep = Deployment(
        **{
            **dep.__dict__,
            "daily_realized_loss_usd": Decimal("105.00"),
            "daily_loss_date": clock.now().date().isoformat(),
        }
    )
    await store.create_deployment(dep)

    step = StepDeployment(store, strategies, feed, broker, clock, ids, audit=audit)
    reconcile = ReconcileDeployment(store, broker, clock, ids)
    loop = ExecutionRunnerLoop(
        store=store,
        leases=leases,
        step_deployment=step,
        reconcile_deployment=reconcile,
        broker=broker,
        clock=clock,
        ids=ids,
        audit=audit,
        owner_id="worker-1",
    )
    await loop.run_once()

    saved = await store.get_deployment("u1", dep.id)
    assert saved is not None
    assert saved.status == DeploymentStatus.PAUSED
    assert len(broker.open_orders) == 0
    assert any(e.action == "execution.demo_daily_loss_paused" for e in audit.events)
