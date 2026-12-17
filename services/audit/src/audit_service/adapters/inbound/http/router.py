"""HTTP routes for the append-only audit service (no PUT, PATCH, or DELETE)."""

from __future__ import annotations

import hmac
from datetime import datetime

from fastapi import APIRouter, Depends, FastAPI, Query, Request, status
from fastapi.responses import JSONResponse

from audit_service.adapters.inbound.http.dependencies import get_container
from audit_service.adapters.inbound.http.schemas import AuditEventIn, AuditEventOut
from audit_service.application.ports.audit_repository import AuditQueryFilters
from audit_service.bootstrap import Container
from audit_service.domain.audit_event import AuditOutcome
from audit_service.domain.errors import DomainError
from trading_shared.auth import CurrentUser, current_user_dependency, require_role
from trading_shared.context import get_request_id
from trading_shared.envelope import Page, PageParams, SuccessResponse, build_pagination, ok
from trading_shared.errors import AppError, render_error
from trading_shared.http import page_params
from trading_shared.redaction import redact_mapping

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


def register_audit_error_mapping(app: FastAPI) -> None:
    """Render every domain error with ``request_id``."""

    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return render_error(exc.http_status, exc.code, str(exc))


def _current_user(request: Request) -> CurrentUser:
    secret = request.app.state.container.settings.jwt_secret_key.get_secret_value()
    return current_user_dependency(lambda: secret)(request.headers.get("authorization"))


def _require_admin(request: Request) -> CurrentUser:
    user = _current_user(request)
    return require_role(lambda: user, "admin")(user)


def _require_service_key(request: Request) -> None:
    """Fail-closed ``X-Service-Key`` verification using constant-time comparison."""
    expected = request.app.state.container.settings.audit_service_key.get_secret_value()
    given = request.headers.get("x-service-key", "")
    if not expected or not expected.strip():
        raise AppError(
            "FORBIDDEN", "Audit service key is not configured", status.HTTP_403_FORBIDDEN
        )
    if not given or not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        raise AppError("FORBIDDEN", "A valid service key is required", status.HTTP_403_FORBIDDEN)


@router.post("/events", status_code=status.HTTP_201_CREATED)
async def ingest_audit_event(
    body: AuditEventIn,
    _: None = Depends(_require_service_key),
    container: Container = Depends(get_container),
) -> SuccessResponse[AuditEventOut]:
    event = await container.record_event.execute(
        user_id=body.user_id,
        actor_role=body.actor_role,
        service=body.service,
        action=body.action,
        resource_type=body.resource_type,
        resource_id=body.resource_id,
        outcome=body.outcome,
        request_id=body.request_id if body.request_id is not None else get_request_id(),
        client_ip=body.client_ip,
        user_agent=body.user_agent,
        metadata=redact_mapping(body.metadata),
        created_at=body.created_at,
    )
    return ok(AuditEventOut.from_domain(event), container.settings.version, "Audit event recorded")


@router.get("/events")
async def list_user_audit_events(
    action: str | None = Query(default=None),
    service: str | None = Query(default=None),
    outcome: AuditOutcome | None = Query(default=None),
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[AuditEventOut]]:
    filters = AuditQueryFilters(
        action=action,
        service=service,
        outcome=outcome,
        date_from=date_from,
        date_to=date_to,
        q=params.q,
    )
    events, total = await container.list_user_events.execute(user.id, filters, params)
    page = Page[AuditEventOut](
        items=[AuditEventOut.from_domain(e) for e in events],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/events/{event_id}")
async def get_user_audit_event(
    event_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[AuditEventOut]:
    event = await container.get_event.execute(user.id, event_id)
    return ok(AuditEventOut.from_domain(event), container.settings.version)


@router.get("/admin/events")
async def list_admin_audit_events(
    user_id: str | None = Query(default=None),
    request_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    service: str | None = Query(default=None),
    outcome: AuditOutcome | None = Query(default=None),
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    params: PageParams = Depends(page_params),
    _: CurrentUser = Depends(_require_admin),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[AuditEventOut]]:
    filters = AuditQueryFilters(
        user_id=user_id,
        request_id=request_id,
        action=action,
        service=service,
        outcome=outcome,
        date_from=date_from,
        date_to=date_to,
        q=params.q,
    )
    events, total = await container.admin_list_events.execute(filters, params)
    page = Page[AuditEventOut](
        items=[AuditEventOut.from_domain(e) for e in events],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)
