"""Composition root for the execution service."""

from __future__ import annotations

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from execution_service.adapters.outbound.http_gateways import (
    BacktesterHttpGateway,
    BridgeMarketDataFeed,
    JournalHttpGateway,
    Mt5BridgeBrokerGateway,
    StrategiesHttpGateway,
)
from execution_service.adapters.outbound.memory_repositories import InMemoryLeaseRepository
from execution_service.adapters.outbound.mongo_leases import MongoLeaseRepository
from execution_service.adapters.outbound.mongo_repositories import MongoExecutionStore
from execution_service.adapters.outbound.paper_broker import PaperBrokerGateway
from execution_service.adapters.outbound.system_clock import SystemClock
from execution_service.adapters.outbound.uuid_ids import UuidIdGenerator
from execution_service.application.ports.execution_ports import (
    BacktesterGateway,
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    JournalGateway,
    LeaseRepository,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.application.use_cases.coordinator import (
    CreateDeployment,
    CreateDeploymentFromBacktest,
    FlattenDeployment,
    GetDeployment,
    GetDeploymentParity,
    GetDeploymentPreflight,
    GetLiveDisclaimer,
    GetLivePreflight,
    ListDeploymentEvents,
    ListDeployments,
    PauseDeployment,
    PromoteToLive,
    ReconcileDeployment,
    ResumeLiveDeployment,
    StartBrokerDemo,
    StartPaper,
    StepDeployment,
    SyncPreflightWarmupCandles,
    TriggerKillSwitch,
)
from execution_service.application.use_cases.quote_hub import QuoteHub
from execution_service.application.use_cases.runner import ExecutionRunnerLoop
from execution_service.settings import ExecutionSettings
from trading_shared.audit import AuditRecorder, build_audit_recorder
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: ExecutionSettings
    mongo_client: AsyncIOMotorClient | None
    store: ExecutionStore
    leases: LeaseRepository
    quote_hub: QuoteHub
    paper_broker: BrokerGateway
    live_broker: BrokerGateway
    create_deployment: CreateDeployment
    create_from_backtest: CreateDeploymentFromBacktest
    get_preflight: GetDeploymentPreflight
    get_live_disclaimer: GetLiveDisclaimer
    get_live_preflight: GetLivePreflight
    sync_preflight_candles: SyncPreflightWarmupCandles
    start_broker_demo: StartBrokerDemo
    flatten_deployment: FlattenDeployment
    get_parity: GetDeploymentParity
    start_paper: StartPaper
    pause_deployment: PauseDeployment
    promote_to_live: PromoteToLive
    resume_live: ResumeLiveDeployment
    step_paper: StepDeployment
    step_live: StepDeployment
    reconcile_paper: ReconcileDeployment
    reconcile_live: ReconcileDeployment
    runner_loop: ExecutionRunnerLoop
    kill_switch: TriggerKillSwitch
    list_deployments: ListDeployments
    get_deployment: GetDeployment
    list_events: ListDeploymentEvents

    async def step_deployment(self, user_id: str, deployment_id: str):
        dep = await self.get_deployment.execute(user_id, deployment_id)
        runner = self.step_paper if dep.mode.is_sim_paper else self.step_live
        return await runner.execute(user_id, deployment_id)

    async def reconcile_deployment(self, user_id: str, deployment_id: str):
        dep = await self.get_deployment.execute(user_id, deployment_id)
        runner = self.reconcile_paper if dep.mode.is_sim_paper else self.reconcile_live
        return await runner.execute(user_id, deployment_id)

    async def create_indexes(self) -> None:
        create = getattr(self.store, "create_indexes", None)
        if create is not None:
            await create()
        lease_create = getattr(self.leases, "create_indexes", None)
        if lease_create is not None:
            await lease_create()

    def close(self) -> None:
        if self.mongo_client is not None:
            self.mongo_client.close()


def build_container(
    settings: ExecutionSettings,
    *,
    store: ExecutionStore | None = None,
    leases: LeaseRepository | None = None,
    strategies: StrategyGateway | None = None,
    backtester: BacktesterGateway | None = None,
    journal: JournalGateway | None = None,
    feed: MarketDataFeed | None = None,
    paper_broker: BrokerGateway | None = None,
    live_broker: BrokerGateway | None = None,
    quote_hub: QuoteHub | None = None,
    clock: Clock | None = None,
    ids: IdGenerator | None = None,
    audit: AuditRecorder | None = None,
) -> Container:
    client = None
    if store is None:
        client = create_mongo_client(settings.mongodb_url)
        db = client[settings.database_name]
        store = MongoExecutionStore(db)
        if leases is None:
            leases = MongoLeaseRepository(db)
    elif leases is None:
        leases = InMemoryLeaseRepository()
    quote_hub = quote_hub or QuoteHub()
    strategies = strategies or StrategiesHttpGateway(
        settings.strategies_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    backtester = backtester or BacktesterHttpGateway(
        settings.backtester_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    journal = journal or JournalHttpGateway(
        settings.journal_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    feed = feed or BridgeMarketDataFeed(
        settings.mt5_bridge_url,
        settings.ingest_service_key.get_secret_value(),
        quote_hub=quote_hub,
        timeout=settings.http_timeout_seconds,
    )
    paper_broker = paper_broker or PaperBrokerGateway()
    live_broker = live_broker or Mt5BridgeBrokerGateway(
        settings.mt5_bridge_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    clock = clock or SystemClock()
    ids = ids or UuidIdGenerator()
    recorder = audit or build_audit_recorder(
        settings.audit_url,
        settings.audit_service_key.get_secret_value() if settings.audit_service_key else None,
    )
    step_live = StepDeployment(
        store,
        strategies,
        feed,
        live_broker,
        clock,
        ids,
        max_stale_seconds=settings.max_quote_stale_seconds,
        audit=recorder,
        journal_enabled=True,
    )
    reconcile_live = ReconcileDeployment(
        store, live_broker, clock, ids, journal=journal, audit=recorder
    )
    runner_loop = ExecutionRunnerLoop(
        store=store,
        leases=leases,
        step_deployment=step_live,
        reconcile_deployment=reconcile_live,
        broker=live_broker,
        clock=clock,
        ids=ids,
        audit=recorder,
        tick_seconds=settings.runner_tick_seconds,
    )
    return Container(
        settings=settings,
        mongo_client=client,
        store=store,
        leases=leases,
        quote_hub=quote_hub,
        paper_broker=paper_broker,
        live_broker=live_broker,
        create_deployment=CreateDeployment(store, strategies, clock, ids),
        create_from_backtest=CreateDeploymentFromBacktest(
            store, backtester, strategies, clock, ids
        ),
        get_preflight=GetDeploymentPreflight(store, live_broker, feed, strategies, clock),
        get_live_disclaimer=GetLiveDisclaimer(),
        get_live_preflight=GetLivePreflight(
            store, live_broker, feed, strategies, backtester, clock
        ),
        sync_preflight_candles=SyncPreflightWarmupCandles(store, live_broker, clock, ids),
        start_broker_demo=StartBrokerDemo(
            store, live_broker, feed, strategies, clock, ids, audit=recorder
        ),
        flatten_deployment=FlattenDeployment(store, live_broker, clock, ids, audit=recorder),
        get_parity=GetDeploymentParity(store, backtester),
        start_paper=StartPaper(store, clock, ids, strategies=strategies),
        pause_deployment=PauseDeployment(store, live_broker, clock, ids),
        promote_to_live=PromoteToLive(
            store,
            live_broker,
            clock,
            ids,
            audit=recorder,
            strategies=strategies,
            backtester=backtester,
            feed=feed,
        ),
        resume_live=ResumeLiveDeployment(store, live_broker, clock, ids, audit=recorder),
        step_paper=StepDeployment(
            store,
            strategies,
            feed,
            paper_broker,
            clock,
            ids,
            max_stale_seconds=settings.max_quote_stale_seconds,
            audit=recorder,
        ),
        step_live=step_live,
        reconcile_paper=ReconcileDeployment(store, paper_broker, clock, ids),
        reconcile_live=reconcile_live,
        runner_loop=runner_loop,
        kill_switch=TriggerKillSwitch(store, live_broker, clock, ids, audit=recorder),
        list_deployments=ListDeployments(store),
        get_deployment=GetDeployment(store),
        list_events=ListDeploymentEvents(store),
    )
