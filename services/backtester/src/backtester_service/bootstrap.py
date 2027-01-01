"""Composition root for backtester service."""

from dataclasses import dataclass

from motor.motor_asyncio import AsyncIOMotorClient

from backtester_service.adapters.outbound.http_gateways import (
    BridgeCandlesSource,
    StrategiesHttpGateway,
)
from backtester_service.adapters.outbound.memory_repositories import (
    InMemoryBacktestBatchRepository,
    InMemoryBacktestBenchmarkRepository,
    InMemoryBacktestTradeRepository,
)
from backtester_service.adapters.outbound.mongo_repositories import (
    MongoBacktestBatchRepository,
    MongoBacktestBenchmarkRepository,
    MongoBacktestRepository,
    MongoBacktestTradeRepository,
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
from backtester_service.application.ports.repositories import (
    BacktestBatchRepository,
    BacktestBenchmarkRepository,
    BacktestRepository,
    BacktestTradeRepository,
    CandleRepository,
)
from backtester_service.application.use_cases.batches import (
    CreateBacktestBatch,
    ExecuteBacktestBatch,
    GetBacktestBatch,
    ListBacktestBatches,
    SetBatchFavorite,
)
from backtester_service.application.use_cases.candles import (
    GetCandleSyncStatus,
    ImportCandlesCsv,
    ListCandleSymbols,
    SyncCandlesFromBridge,
)
from backtester_service.application.use_cases.runs import (
    ExecuteBacktestJob,
    GetRigorRunForVersion,
    GetRun,
    GetRunBenchmarks,
    GetRunCostSensitivity,
    GetTradeContext,
    ListRuns,
    ListRunTrades,
    RunBacktest,
    SetRunFavorite,
)
from backtester_service.settings import BacktesterSettings
from trading_shared.mongo import create_mongo_client


@dataclass(frozen=True)
class Container:
    settings: BacktesterSettings
    mongo_client: AsyncIOMotorClient | None
    runs: BacktestRepository
    candles: CandleRepository
    trades_repo: BacktestTradeRepository
    benchmarks_repo: BacktestBenchmarkRepository
    batches_repo: BacktestBatchRepository
    run_backtest: RunBacktest
    execute_job: ExecuteBacktestJob
    create_batch: CreateBacktestBatch
    execute_batch: ExecuteBacktestBatch
    list_batches: ListBacktestBatches
    get_batch: GetBacktestBatch
    set_batch_favorite: SetBatchFavorite
    list_runs: ListRuns
    set_run_favorite: SetRunFavorite
    get_run: GetRun
    list_run_trades: ListRunTrades
    get_run_benchmarks: GetRunBenchmarks
    get_run_cost_sensitivity: GetRunCostSensitivity
    get_trade_context: GetTradeContext
    get_rigor_run: GetRigorRunForVersion
    import_candles_csv: ImportCandlesCsv
    list_candle_symbols: ListCandleSymbols
    sync_candles_from_bridge: SyncCandlesFromBridge
    get_candle_sync_status: GetCandleSyncStatus

    async def create_indexes(self) -> None:
        for repo in (
            self.runs,
            self.candles,
            self.trades_repo,
            self.benchmarks_repo,
            self.batches_repo,
        ):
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
    trades_repo: BacktestTradeRepository | None = None,
    benchmarks_repo: BacktestBenchmarkRepository | None = None,
    batches_repo: BacktestBatchRepository | None = None,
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
        trades_repo = trades_repo or MongoBacktestTradeRepository(db)
        benchmarks_repo = benchmarks_repo or MongoBacktestBenchmarkRepository(db)
        batches_repo = batches_repo or MongoBacktestBatchRepository(db)
    else:
        if trades_repo is None:
            trades_repo = (
                MongoBacktestTradeRepository(runs.db)
                if isinstance(runs, MongoBacktestRepository)
                else InMemoryBacktestTradeRepository()
            )
        if benchmarks_repo is None:
            benchmarks_repo = (
                MongoBacktestBenchmarkRepository(runs.db)
                if isinstance(runs, MongoBacktestRepository)
                else InMemoryBacktestBenchmarkRepository()
            )
        if batches_repo is None:
            batches_repo = (
                MongoBacktestBatchRepository(runs.db)
                if isinstance(runs, MongoBacktestRepository)
                else InMemoryBacktestBatchRepository()
            )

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
    run_backtest_uc = RunBacktest(runs, strategies, clock, ids)
    execute_job_uc = ExecuteBacktestJob(
        runs,
        candles,
        market_source,
        strategies,
        clock,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
    )
    return Container(
        settings=settings,
        mongo_client=client,
        runs=runs,
        candles=candles,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
        batches_repo=batches_repo,
        run_backtest=run_backtest_uc,
        execute_job=execute_job_uc,
        create_batch=CreateBacktestBatch(batches_repo, run_backtest_uc, strategies, clock, ids),
        execute_batch=ExecuteBacktestBatch(
            batches_repo,
            runs,
            execute_job_uc,
            clock,
            max_concurrency=settings.batch_max_concurrency,
        ),
        list_batches=ListBacktestBatches(batches_repo),
        get_batch=GetBacktestBatch(batches_repo),
        set_batch_favorite=SetBatchFavorite(batches_repo),
        list_runs=ListRuns(runs),
        set_run_favorite=SetRunFavorite(runs),
        get_run=GetRun(runs),
        list_run_trades=ListRunTrades(runs, trades_repo),
        get_run_benchmarks=GetRunBenchmarks(runs, benchmarks_repo),
        get_run_cost_sensitivity=GetRunCostSensitivity(runs, benchmarks_repo),
        get_trade_context=GetTradeContext(runs, trades_repo, candles),
        get_rigor_run=GetRigorRunForVersion(runs, benchmarks_repo),
        import_candles_csv=ImportCandlesCsv(candles, clock),
        list_candle_symbols=ListCandleSymbols(candles, market_source),
        sync_candles_from_bridge=SyncCandlesFromBridge(market_source),
        get_candle_sync_status=GetCandleSyncStatus(market_source),
    )
