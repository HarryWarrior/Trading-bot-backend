"""HTTP routes for the execution coordinator service."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from execution_service.adapters.inbound.http.dependencies import get_container
from execution_service.adapters.inbound.http.schemas import (
    BookMismatchOut,
    CapabilitiesOut,
    CreateDeploymentIn,
    DeploymentEnvelope,
    DeploymentEventsOut,
    DeploymentOut,
    KillSwitchIn,
    KillSwitchOut,
    PromoteLiveIn,
    ReconcileOut,
    SessionRecordOut,
    StepResultOut,
)
from execution_service.bootstrap import Container
from execution_service.domain.capabilities import get_capabilities
from execution_service.domain.errors import DomainError
from trading_shared.auth import CurrentUser, current_user_dependency
from trading_shared.envelope import Page, PageParams, SuccessResponse, build_pagination, ok
from trading_shared.errors import ErrorBody, ErrorResponse
from trading_shared.http import page_params

T = TypeVar("T")

router = APIRouter(prefix="/api/v1/execution", tags=["execution"])


def _current_user(request: Request) -> CurrentUser:
    secret = request.app.state.container.settings.jwt_secret_key.get_secret_value()
    return current_user_dependency(lambda: secret)(request.headers.get("authorization"))


def _paginate(items: Sequence[T], params: PageParams) -> tuple[list[T], int]:
    start = (params.page - 1) * params.page_size
    return list(items[start : start + params.page_size]), len(items)


def register_execution_error_mapping(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        body = ErrorResponse(error=ErrorBody(code=exc.code, message=str(exc)))
        return JSONResponse(status_code=exc.http_status, content=body.model_dump(mode="json"))


@router.get("/capabilities/{broker}")
async def read_capabilities(
    broker: str,
    _user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[CapabilitiesOut]:
    return ok(CapabilitiesOut.from_domain(get_capabilities(broker)), container.settings.version)


@router.post("/deployments", status_code=201)
async def create_deployment(
    body: CreateDeploymentIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.create_deployment.execute(
        user_id=user.id,
        name=body.name,
        strategy_id=body.strategy_id,
        strategy_version_id=body.strategy_version_id,
        symbol=body.symbol,
        timeframe=body.timeframe,
        account_ref=body.account_ref,
        min_paper_trades=body.min_paper_trades,
    )
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Deployment created",
    )


@router.get("/deployments")
async def list_deployments(
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[DeploymentOut]]:
    deps = await container.list_deployments.execute(user.id)
    paged, total = _paginate(deps, params)
    page = Page[DeploymentOut](
        items=[DeploymentOut.from_domain(d) for d in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/deployments/{deployment_id}")
async def get_deployment(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.get_deployment.execute(user.id, deployment_id)
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
    )


@router.post("/deployments/{deployment_id}/start-paper")
async def start_paper(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.start_paper.execute(user.id, deployment_id)
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Paper trading started",
    )


@router.post("/deployments/{deployment_id}/pause")
async def pause_deployment(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.pause_deployment.execute(user.id, deployment_id)
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Deployment paused",
    )


@router.post("/deployments/{deployment_id}/promote-live")
async def promote_live(
    deployment_id: str,
    body: PromoteLiveIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.promote_to_live.execute(
        user_id=user.id,
        deployment_id=deployment_id,
        expected_trade_mode=body.expected_trade_mode,
        max_daily_loss_usd=body.max_daily_loss_usd,
        max_position_lots=body.max_position_lots,
        max_open_positions=body.max_open_positions,
        allowed_symbols=body.allowed_symbols,
        expires_at=body.expires_at,
        consent_phrase=body.consent_phrase,
    )
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Deployment promoted to live with immutable Mandate",
    )


@router.post("/deployments/{deployment_id}/step")
async def step_deployment(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[StepResultOut]:
    res = await container.step_deployment(user.id, deployment_id)
    return ok(StepResultOut.from_domain(res), container.settings.version, "Cycle stepped")


@router.post("/deployments/{deployment_id}/reconcile")
async def reconcile_deployment(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[ReconcileOut]:
    dep, mismatches = await container.reconcile_deployment(user.id, deployment_id)
    return ok(
        ReconcileOut(
            deployment=DeploymentOut.from_domain(dep),
            mismatches=[BookMismatchOut.from_domain(m) for m in mismatches],
            ok=len(mismatches) == 0,
        ),
        container.settings.version,
    )


@router.get("/deployments/{deployment_id}/events")
async def list_deployment_events(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEventsOut]:
    records, chain_valid = await container.list_events.execute(user.id, deployment_id)
    return ok(
        DeploymentEventsOut(
            items=[SessionRecordOut.from_domain(r) for r in records],
            chain_valid=chain_valid,
        ),
        container.settings.version,
    )


@router.get("/kill-switch")
async def get_kill_switch(
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[KillSwitchOut]:
    ks = await container.kill_switch.get(user.id)
    return ok(KillSwitchOut.from_domain(ks), container.settings.version)


@router.post("/kill-switch/halt")
async def halt_all(
    body: KillSwitchIn | None = None,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[KillSwitchOut]:
    reason = body.reason if body is not None else "Manual emergency HALT"
    ks, halted_count = await container.kill_switch.halt(user.id, reason)
    return ok(
        KillSwitchOut.from_domain(ks, halted_count=halted_count),
        container.settings.version,
        "Global HALT activated",
    )


@router.post("/kill-switch/resume")
async def resume_all(
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[KillSwitchOut]:
    ks = await container.kill_switch.resume(user.id)
    return ok(KillSwitchOut.from_domain(ks), container.settings.version, "Global HALT cleared")
