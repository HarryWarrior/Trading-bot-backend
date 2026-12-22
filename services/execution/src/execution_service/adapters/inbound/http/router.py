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
    CreateDeploymentFromBacktestIn,
    CreateDeploymentIn,
    DeploymentEnvelope,
    DeploymentEventsOut,
    DeploymentOut,
    FlattenOut,
    KillSwitchIn,
    KillSwitchOut,
    LiveDisclaimerOut,
    LivePreflightOut,
    ParityDriftOut,
    PreflightOut,
    PromoteLiveIn,
    ReconcileOut,
    SessionRecordOut,
    StartBrokerDemoIn,
    StepResultOut,
    SyncCandleJobOut,
    SyncCandlesOut,
)
from execution_service.bootstrap import Container
from execution_service.domain.capabilities import get_capabilities
from execution_service.domain.errors import DomainError, SandboxExecutionForbidden
from trading_shared.auth import CurrentUser, current_user_dependency
from trading_shared.envelope import Page, PageParams, SuccessResponse, build_pagination, ok
from trading_shared.errors import render_error
from trading_shared.http import page_params

T = TypeVar("T")

router = APIRouter(prefix="/api/v1/execution", tags=["execution"])


def _current_user(request: Request) -> CurrentUser:
    secret = request.app.state.container.settings.jwt_secret_key.get_secret_value()
    user = current_user_dependency(lambda: secret)(request.headers.get("authorization"))
    if user.account_kind == "discovery_sandbox":
        raise SandboxExecutionForbidden(
            "Discovery sandbox accounts cannot access execution endpoints"
        )
    return user


def _paginate(items: Sequence[T], params: PageParams) -> tuple[list[T], int]:
    start = (params.page - 1) * params.page_size
    return list(items[start : start + params.page_size]), len(items)


def register_execution_error_mapping(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return render_error(exc.http_status, exc.code, str(exc))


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
        mode_target=body.mode_target,
        broker_symbol=body.broker_symbol,
        baseline_backtest_run_id=body.baseline_backtest_run_id,
        risk_config=None if body.risk_config is None else body.risk_config.to_domain(),
        execution_guards=(
            None if body.execution_guards is None else body.execution_guards.to_domain()
        ),
        allow_min_lot_floor_override=body.allow_min_lot_floor_override,
    )
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Deployment created",
    )


@router.post("/deployments/from-backtest/{run_id}", status_code=201)
async def create_deployment_from_backtest(
    run_id: str,
    body: CreateDeploymentFromBacktestIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.create_from_backtest.execute(
        user_id=user.id,
        run_id=run_id,
        account_ref=body.account_ref,
        name=body.name,
        broker_symbol=body.broker_symbol,
        min_paper_trades=body.min_paper_trades,
        allow_min_lot_floor_override=body.allow_min_lot_floor_override,
    )
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Deployment created from backtest",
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


@router.get("/deployments/{deployment_id}/preflight")
async def get_preflight(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[PreflightOut]:
    report = await container.get_preflight.execute(user.id, deployment_id)
    return ok(PreflightOut.from_domain(report), container.settings.version)


@router.post("/deployments/{deployment_id}/preflight/sync-candles", status_code=202)
async def sync_preflight_candles(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[SyncCandlesOut]:
    jobs = await container.sync_preflight_candles.execute(user.id, deployment_id)
    return ok(
        SyncCandlesOut(
            deployment_id=deployment_id,
            jobs=[SyncCandleJobOut(**j) for j in jobs],
        ),
        container.settings.version,
        "Warmup candle sync queued",
    )


@router.post("/deployments/{deployment_id}/start-broker-demo")
async def start_broker_demo(
    deployment_id: str,
    body: StartBrokerDemoIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.start_broker_demo.execute(
        user_id=user.id,
        deployment_id=deployment_id,
        max_daily_loss_usd=body.max_daily_loss_usd,
        max_position_lots=body.max_position_lots,
        max_open_positions=body.max_open_positions,
        max_consecutive_losses=body.max_consecutive_losses,
        auto_pause_on_breach=body.auto_pause_on_breach,
        allow_min_lot_floor_override=body.allow_min_lot_floor_override,
    )
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Broker-demo trading started",
    )


@router.post("/deployments/{deployment_id}/flatten")
async def flatten_deployment(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[FlattenOut]:
    res = await container.flatten_deployment.execute(user.id, deployment_id)
    return ok(
        FlattenOut(
            deployment=DeploymentOut.from_domain(res["deployment"]),
            command_id=res["command_id"],
            broker_command_id=res["broker_command_id"],
            status=res["status"],
        ),
        container.settings.version,
        "Flatten command queued",
    )


@router.get("/deployments/{deployment_id}/parity")
async def get_parity(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[ParityDriftOut]:
    report = await container.get_parity.execute(user.id, deployment_id)
    return ok(ParityDriftOut.from_domain(report), container.settings.version)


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


@router.get("/live-disclaimer")
async def get_live_disclaimer(
    _user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[LiveDisclaimerOut]:
    disclaimer = container.get_live_disclaimer.execute()
    return ok(LiveDisclaimerOut.from_domain(disclaimer), container.settings.version)


@router.get("/deployments/{deployment_id}/live-preflight")
async def get_live_preflight(
    deployment_id: str,
    target_account_ref: str | None = None,
    target_broker_symbol: str | None = None,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[LivePreflightOut]:
    report = await container.get_live_preflight.execute(
        user.id,
        deployment_id,
        target_account_ref=target_account_ref,
        target_broker_symbol=target_broker_symbol,
    )
    return ok(LivePreflightOut.from_domain(report), container.settings.version)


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
        target_account_ref=body.target_account_ref,
        target_broker_symbol=body.target_broker_symbol,
        max_consecutive_losses=body.max_consecutive_losses,
        allow_min_lot_floor_override=body.allow_min_lot_floor_override,
        disclaimer_input=(
            None if body.disclaimer_acceptance is None else body.disclaimer_acceptance.to_domain()
        ),
    )
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "Deployment promoted to live with immutable Mandate",
    )


@router.post("/deployments/{deployment_id}/resume-live")
async def resume_live(
    deployment_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[DeploymentEnvelope]:
    dep = await container.resume_live.execute(user.id, deployment_id)
    return ok(
        DeploymentEnvelope(deployment=DeploymentOut.from_domain(dep)),
        container.settings.version,
        "LIVE deployment resumed manually",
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
