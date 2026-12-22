"""Composition root: wires repositories, gateways, clock, ids, audit, and use cases."""

from __future__ import annotations

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from strategies_service.adapters.outbound.http_backtester_gateway import HttpBacktesterGateway
from strategies_service.adapters.outbound.mongo_strategy_repository import (
    MongoStrategyRepository,
)
from strategies_service.adapters.outbound.system_clock import SystemClock
from strategies_service.adapters.outbound.uuid_ids import UuidIdGenerator
from strategies_service.application.ports.backtester_gateway import BacktesterGateway
from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.ids import IdGenerator
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.application.use_cases.add_version import AddStrategyVersion
from strategies_service.application.use_cases.check_promotion_readiness import (
    CheckPromotionReadiness,
)
from strategies_service.application.use_cases.create_strategy import CreateStrategy
from strategies_service.application.use_cases.evaluate_version import EvaluateVersion
from strategies_service.application.use_cases.export_strategy_version import (
    ExportStrategyVersion,
)
from strategies_service.application.use_cases.get_builder_catalog import GetBuilderCatalog
from strategies_service.application.use_cases.get_strategy import GetStrategy
from strategies_service.application.use_cases.list_catalog import ListCatalog
from strategies_service.application.use_cases.list_strategies import ListStrategies
from strategies_service.application.use_cases.update_strategy_flags import (
    SetStrategyFavorite,
    SetStrategyLock,
)
from strategies_service.application.use_cases.validate_dsl import ValidateDsl
from strategies_service.settings import StrategiesSettings
from trading_shared.audit import AuditRecorder, build_audit_recorder
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: StrategiesSettings
    mongo_client: AsyncIOMotorClient | None
    repository: StrategyRepository
    list_catalog: ListCatalog
    get_builder_catalog: GetBuilderCatalog
    validate_dsl: ValidateDsl
    create_strategy: CreateStrategy
    add_version: AddStrategyVersion
    list_strategies: ListStrategies
    get_strategy: GetStrategy
    evaluate_version: EvaluateVersion
    check_promotion_readiness: CheckPromotionReadiness
    export_strategy_version: ExportStrategyVersion
    set_strategy_favorite: SetStrategyFavorite
    set_strategy_lock: SetStrategyLock

    async def create_indexes(self) -> None:
        create = getattr(self.repository, "create_indexes", None)
        if create is not None:
            await create()

    def close(self) -> None:
        if self.mongo_client is not None:
            self.mongo_client.close()


def build_container(
    settings: StrategiesSettings,
    repository: StrategyRepository | None = None,
    clock: Clock | None = None,
    ids: IdGenerator | None = None,
    backtester: BacktesterGateway | None = None,
    audit: AuditRecorder | None = None,
) -> Container:
    client = None
    if repository is None:
        client = create_mongo_client(settings.mongodb_url)
        repository = MongoStrategyRepository(client[settings.database_name])
    clock = clock or SystemClock()
    ids = ids or UuidIdGenerator()
    backtester = backtester or HttpBacktesterGateway(
        settings.backtester_base_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    recorder = audit or build_audit_recorder(
        settings.audit_url,
        settings.audit_service_key.get_secret_value() if settings.audit_service_key else None,
    )
    return Container(
        settings=settings,
        mongo_client=client,
        repository=repository,
        list_catalog=ListCatalog(),
        get_builder_catalog=GetBuilderCatalog(),
        validate_dsl=ValidateDsl(),
        create_strategy=CreateStrategy(repository, clock, ids, audit=recorder),
        add_version=AddStrategyVersion(repository, clock, ids, audit=recorder),
        list_strategies=ListStrategies(repository),
        get_strategy=GetStrategy(repository),
        evaluate_version=EvaluateVersion(repository),
        check_promotion_readiness=CheckPromotionReadiness(repository, backtester, audit=recorder),
        export_strategy_version=ExportStrategyVersion(repository, clock, audit=recorder),
        set_strategy_favorite=SetStrategyFavorite(repository, clock, audit=recorder),
        set_strategy_lock=SetStrategyLock(repository, clock, audit=recorder),
    )
