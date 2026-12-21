from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from execution_service.adapters.inbound.http.router import (
    register_execution_error_mapping,
    router,
)
from execution_service.adapters.inbound.http.ws_quotes import ws_router
from execution_service.application.ports.execution_ports import (
    BacktesterGateway,
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    JournalGateway,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.application.use_cases.quote_hub import QuoteHub
from execution_service.bootstrap import build_container
from execution_service.settings import ExecutionSettings
from trading_shared.audit import AuditRecorder
from trading_shared.errors import register_error_handlers
from trading_shared.logging import configure_logging
from trading_shared.request_id import RequestIdMiddleware


def create_app(
    settings: ExecutionSettings | None = None,
    *,
    store: ExecutionStore | None = None,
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
) -> FastAPI:
    settings = settings or ExecutionSettings()
    configure_logging(settings.log_level, service_name=settings.service_name)
    container = build_container(
        settings,
        store=store,
        strategies=strategies,
        backtester=backtester,
        journal=journal,
        feed=feed,
        paper_broker=paper_broker,
        live_broker=live_broker,
        quote_hub=quote_hub,
        clock=clock,
        ids=ids,
        audit=audit,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await container.create_indexes()
        if settings.runner_enabled:
            container.runner_loop.start()
        try:
            yield
        finally:
            if settings.runner_enabled:
                await container.runner_loop.stop()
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
    register_execution_error_mapping(app)
    app.include_router(router)
    app.include_router(ws_router)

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
