from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backtester_service.adapters.inbound.http.router import (
    register_backtester_error_mapping,
    router,
)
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
from backtester_service.bootstrap import build_container
from backtester_service.settings import BacktesterSettings
from trading_shared.errors import register_error_handlers
from trading_shared.logging import configure_logging
from trading_shared.request_id import RequestIdMiddleware


def create_app(
    settings: BacktesterSettings | None = None,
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
) -> FastAPI:
    settings = settings or BacktesterSettings()
    configure_logging(settings.log_level, service_name=settings.service_name)
    container = build_container(
        settings,
        runs=runs,
        candles=candles,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
        batches_repo=batches_repo,
        strategies=strategies,
        market_source=market_source,
        clock=clock,
        ids=ids,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await container.create_indexes()
        try:
            yield
        finally:
            container.close()

    app = FastAPI(
        title=f"{settings.service_name} service",
        version=settings.version,
        lifespan=lifespan,
    )
    app.state.container = container
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)
    register_backtester_error_mapping(app)
    app.include_router(router)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "healthy", "service": settings.service_name}

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
