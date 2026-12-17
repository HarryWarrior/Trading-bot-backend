"""FastAPI application factory for the audit service."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from audit_service.adapters.inbound.http.router import register_audit_error_mapping, router
from audit_service.application.ports.audit_repository import AuditRepository
from audit_service.bootstrap import build_container
from audit_service.settings import AuditSettings
from trading_shared.errors import register_error_handlers
from trading_shared.logging import configure_logging
from trading_shared.request_id import RequestIdMiddleware


def create_app(
    settings: AuditSettings | None = None,
    repository: AuditRepository | None = None,
) -> FastAPI:
    settings = settings or AuditSettings()
    configure_logging(settings.log_level, service_name=settings.service_name)
    container = build_container(settings, repository=repository)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await container.ensure_indexes()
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
    register_audit_error_mapping(app)
    app.include_router(router)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "healthy", "service": settings.service_name}

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Create ``audit_service.main:app`` lazily so importing the module needs no secrets."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
