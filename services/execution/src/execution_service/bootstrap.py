"""Composition root for the execution service."""

from __future__ import annotations

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from execution_service.adapters.outbound.http_gateways import (
    BridgeMarketDataFeed,
    Mt5BridgeBrokerGateway,
    StrategiesHttpGateway,
)
from execution_service.adapters.outbound.mongo_repositories import MongoExecutionStore
from execution_service.adapters.outbound.paper_broker import PaperBrokerGateway
from execution_service.adapters.outbound.system_clock import SystemClock
from execution_service.adapters.outbound.uuid_ids import UuidIdGenerator
from execution_service.application.ports.execution_ports import (
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.application.use_cases.coordinator import (
    CreateDeployment,
    GetDeployment,
    ListDeploymentEvents,
    ListDeployments,
    PauseDeployment,
    PromoteToLive,
    ReconcileDeployment,
    StartPaper,
    StepDeployment,
    TriggerKillSwitch,
)
from execution_service.application.use_cases.quote_hub import QuoteHub
from execution_service.domain.deployment import DeploymentMode
from execution_service.settings import ExecutionSettings
from trading_shared.audit import AuditRecorder, build_audit_recorder
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: ExecutionSettings
    mongo_client: AsyncIOMotorClient | None
    store: ExecutionStore
    quote_hub: QuoteHub
    paper_broker: BrokerGateway
    live_broker: BrokerGateway
    create_deployment: CreateDeployment
    start_paper: StartPaper
    pause_deployment: PauseDeployment
    promote_to_live: PromoteToLive
    step_paper: StepDeployment
    step_live: StepDeployment
    reconcile_paper: ReconcileDeployment
    reconcile_live: ReconcileDeployment
    kill_switch: TriggerKillSwitch
    list_deployments: ListDeployments
    get_deployment: GetDeployment
    list_events: ListDeploymentEvents

    async def step_deployment(self, user_id: str, deployment_id: str):
        dep = await self.get_deployment.execute(user_id, deployment_id)
        runner = self.step_paper if dep.mode == DeploymentMode.PAPER else self.step_live
        return await runner.execute(user_id, deployment_id)

    async def reconcile_deployment(self, user_id: str, deployment_id: str):
        dep = await self.get_deployment.execute(user_id, deployment_id)
        runner = self.reconcile_paper if dep.mode == DeploymentMode.PAPER else self.reconcile_live
        return await runner.execute(user_id, deployment_id)

    async def create_indexes(self) -> None:
        create = getattr(self.store, "create_indexes", None)
        if create is not None:
            await create()

    def close(self) -> None:
        if self.mongo_client is not None:
            self.mongo_client.close()


def build_container(
    settings: ExecutionSettings,
    *,
    store: ExecutionStore | None = None,
    strategies: StrategyGateway | None = None,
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
    quote_hub = quote_hub or QuoteHub()
    strategies = strategies or StrategiesHttpGateway(
        settings.strategies_url,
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
    return Container(
        settings=settings,
        mongo_client=client,
        store=store,
        quote_hub=quote_hub,
        paper_broker=paper_broker,
        live_broker=live_broker,
        create_deployment=CreateDeployment(store, strategies, clock, ids),
        start_paper=StartPaper(store, clock, ids, strategies=strategies),
        pause_deployment=PauseDeployment(store, live_broker, clock, ids),
        promote_to_live=PromoteToLive(
            store, live_broker, clock, ids, audit=recorder, strategies=strategies
        ),
        step_paper=StepDeployment(
            store,
            strategies,
            feed,
            paper_broker,
            clock,
            ids,
            max_stale_seconds=settings.max_quote_stale_seconds,
        ),
        step_live=StepDeployment(
            store,
            strategies,
            feed,
            live_broker,
            clock,
            ids,
            max_stale_seconds=settings.max_quote_stale_seconds,
        ),
        reconcile_paper=ReconcileDeployment(store, paper_broker, clock, ids),
        reconcile_live=ReconcileDeployment(store, live_broker, clock, ids),
        kill_switch=TriggerKillSwitch(store, live_broker, clock, ids, audit=recorder),
        list_deployments=ListDeployments(store),
        get_deployment=GetDeployment(store),
        list_events=ListDeploymentEvents(store),
    )
