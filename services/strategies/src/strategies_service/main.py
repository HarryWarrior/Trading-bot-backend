from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from strategies_service.adapters.inbound.http.router import (
    register_strategies_error_mapping,
    router,
)
from strategies_service.application.ports.backtester_gateway import BacktesterGateway
from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.ids import IdGenerator
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.bootstrap import build_container
from strategies_service.settings import StrategiesSettings
from trading_shared.audit import AuditRecorder
from trading_shared.errors import register_error_handlers
from trading_shared.logging import configure_logging
from trading_shared.request_id import RequestIdMiddleware


def create_app(
    settings: StrategiesSettings | None = None,
    repository: StrategyRepository | None = None,
    clock: Clock | None = None,
    ids: IdGenerator | None = None,
    backtester: BacktesterGateway | None = None,
    audit: AuditRecorder | None = None,
) -> FastAPI:
    settings = settings or StrategiesSettings()
    configure_logging(settings.log_level, service_name=settings.service_name)
    container = build_container(
        settings,
        repository=repository,
        clock=clock,
        ids=ids,
        backtester=backtester,
        audit=audit,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await container.create_indexes()
        try:
            yield
        finally:
            container.close()

    app = FastAPI(
        title=f"{settings.service_name} service", version=settings.version, lifespan=lifespan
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
    register_strategies_error_mapping(app)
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
