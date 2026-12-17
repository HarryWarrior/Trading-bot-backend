"""Composition root for backtester service."""

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from backtester_service.adapters.outbound.http_gateways import (
    BridgeCandlesSource,
    StrategiesHttpGateway,
)
from backtester_service.adapters.outbound.mongo_repositories import (
    MongoBacktestRepository,
    MongoCandleRepository,
)
from backtester_service.adapters.outbound.system_clock import SystemClock
from backtester_service.adapters.outbound.uuid_ids import UuidIdGenerator
from backtester_service.application.ports.gateways import (
    Clock,
    IdGenerator,
    MarketDataSource,
    StrategyGateway,
)
from backtester_service.application.ports.repositories import BacktestRepository, CandleRepository
from backtester_service.application.use_cases.candles import (
    GetCandleSyncStatus,
    ImportCandlesCsv,
    ListCandleSymbols,
    SyncCandlesFromBridge,
)
from backtester_service.application.use_cases.runs import (
    ExecuteBacktestJob,
    GetRun,
    ListRuns,
    ListRunTrades,
    RunBacktest,
)
from backtester_service.settings import BacktesterSettings
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: BacktesterSettings
    mongo_client: AsyncIOMotorClient | None
    runs: BacktestRepository
    candles: CandleRepository
    run_backtest: RunBacktest
    execute_job: ExecuteBacktestJob
    list_runs: ListRuns
    get_run: GetRun
    list_run_trades: ListRunTrades
    import_candles_csv: ImportCandlesCsv
    list_candle_symbols: ListCandleSymbols
    sync_candles_from_bridge: SyncCandlesFromBridge
    get_candle_sync_status: GetCandleSyncStatus

    async def create_indexes(self) -> None:
        for repo in (self.runs, self.candles):
            create = getattr(repo, "create_indexes", None)
            if create is not None:
                await create()

    def close(self) -> None:
        if self.mongo_client is not None:
            self.mongo_client.close()


def build_container(
    settings: BacktesterSettings,
    *,
    runs: BacktestRepository | None = None,
    candles: CandleRepository | None = None,
    strategies: StrategyGateway | None = None,
    market_source: MarketDataSource | None = None,
    clock: Clock | None = None,
    ids: IdGenerator | None = None,
) -> Container:
    client = None
    if runs is None or candles is None:
        client = create_mongo_client(settings.mongodb_url)
        db = client[settings.database_name]
        runs = runs or MongoBacktestRepository(db)
        candles = candles or MongoCandleRepository(db)
    strategies = strategies or StrategiesHttpGateway(
        settings.strategies_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    market_source = market_source or BridgeCandlesSource(
        settings.mt5_bridge_url,
        settings.ingest_service_key.get_secret_value(),
        timeout=settings.http_timeout_seconds,
    )
    clock = clock or SystemClock()
    ids = ids or UuidIdGenerator()
    return Container(
        settings=settings,
        mongo_client=client,
        runs=runs,
        candles=candles,
        run_backtest=RunBacktest(runs, strategies, clock, ids),
        execute_job=ExecuteBacktestJob(runs, candles, market_source, strategies, clock),
        list_runs=ListRuns(runs),
        get_run=GetRun(runs),
        list_run_trades=ListRunTrades(runs),
        import_candles_csv=ImportCandlesCsv(candles, clock),
        list_candle_symbols=ListCandleSymbols(candles, market_source),
        sync_candles_from_bridge=SyncCandlesFromBridge(market_source),
        get_candle_sync_status=GetCandleSyncStatus(market_source),
    )
