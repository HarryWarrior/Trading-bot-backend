"""HTTP routes for the strategies service."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Body, Depends, FastAPI, Query, Request, status
from fastapi.responses import JSONResponse

from strategies_service.adapters.inbound.http.dependencies import (
    get_container,
    get_current_user,
)
from strategies_service.adapters.inbound.http.schemas import (
    AddVersionIn,
    BuilderCatalogOut,
    BuilderIndicatorSpecOut,
    BuilderLimitsOut,
    BuilderOperatorSpecOut,
    CatalogOut,
    CausalSignalOut,
    CreateStrategyIn,
    EvaluateIn,
    EvaluateOut,
    InternalEvaluateIn,
    InternalSignalsIn,
    InternalSignalsOut,
    OrderIntentOut,
    PromotionReadinessIn,
    PromotionReadinessOut,
    SetStrategyFavoriteIn,
    SetStrategyLockIn,
    StarterBlueprintOut,
    StrategyConfigExportOut,
    StrategyCreatedOut,
    StrategyDetailOut,
    StrategyOut,
    StrategyVersionOut,
    TemplateOut,
    ValidateDslIn,
    ValidateDslOut,
    VersionEnvelope,
)
from strategies_service.bootstrap import Container
from strategies_service.domain.errors import DomainError
from trading_shared.auth import CurrentUser
from trading_shared.envelope import Page, PageParams, SuccessResponse, build_pagination, ok
from trading_shared.errors import AppError, render_error
from trading_shared.http import page_params

router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"])


def _require_service_key(request: Request) -> None:
    expected = request.app.state.container.settings.ingest_service_key.get_secret_value()
    given = request.headers.get("x-service-key", "")
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        raise AppError("FORBIDDEN", "A valid service key is required", status.HTTP_403_FORBIDDEN)


def register_strategies_error_mapping(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return render_error(
            exc.http_status, exc.code, str(exc), details=getattr(exc, "details", None)
        )


@router.get("/catalog", response_model=SuccessResponse[CatalogOut])
async def list_catalog(
    _user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[CatalogOut]:
    templates = container.list_catalog.execute()
    return ok(
        CatalogOut(items=[TemplateOut.from_domain(t) for t in templates]),
        container.settings.version,
    )


@router.get("/builder/catalog", response_model=SuccessResponse[BuilderCatalogOut])
async def get_builder_catalog(
    _user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[BuilderCatalogOut]:
    cat = container.get_builder_catalog.execute()
    return ok(
        BuilderCatalogOut(
            indicators=[BuilderIndicatorSpecOut.from_domain(i) for i in cat["indicators"]],
            operators=[BuilderOperatorSpecOut.from_domain(o) for o in cat["operators"]],
            timeframes=cat["timeframes"],
            limits=BuilderLimitsOut(**cat["limits"]),
            blueprints=[StarterBlueprintOut.from_domain(b) for b in cat["blueprints"]],
        ),
        container.settings.version,
    )


@router.post("/builder/validate", response_model=SuccessResponse[ValidateDslOut])
async def validate_builder_dsl(
    body: ValidateDslIn,
    _user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[ValidateDslOut]:
    result = container.validate_dsl.execute(
        definition=body.definition,
        risk_config=body.risk_config,
        execution_guards=body.execution_guards,
    )
    return ok(ValidateDslOut.from_domain(result), container.settings.version)


@router.post("", status_code=status.HTTP_201_CREATED)
@router.post("/", status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def create_strategy(
    body: CreateStrategyIn,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[StrategyCreatedOut]:
    strategy, version = await container.create_strategy.execute(
        user.id,
        name=body.name,
        kind=body.kind,
        template_key=body.template_key,
        params=body.params,
        blueprint_key=body.blueprint_key,
        definition=body.definition,
        description=body.description,
        notes=body.notes,
        risk_config=body.risk_config,
        execution_guards=body.execution_guards,
    )
    out = StrategyCreatedOut(
        strategy=StrategyOut.from_domain(strategy),
        version=StrategyVersionOut.from_domain(version),
    )
    return ok(out, container.settings.version, "Strategy created")


@router.get("")
@router.get("/", include_in_schema=False)
async def list_strategies(
    params: PageParams = Depends(page_params),
    favorites_only: bool = Query(default=False),
    locked_only: bool = Query(default=False),
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[StrategyOut]]:
    items, total = await container.list_strategies.execute(
        user.id,
        params,
        favorites_only=favorites_only,
        locked_only=locked_only,
    )
    page = Page[StrategyOut](
        items=[StrategyOut.from_domain(s) for s in items],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/internal/resolve", dependencies=[Depends(_require_service_key)])
async def internal_resolve(
    user_id: str = Query(min_length=1),
    strategy_id: str = Query(min_length=1),
    version_id: str | None = Query(default=None),
    container: Container = Depends(get_container),
) -> SuccessResponse[VersionEnvelope]:
    strategy, versions = await container.get_strategy.execute(user_id, strategy_id)
    if version_id is None:
        chosen = next(
            (v for v in versions if v.version_number == strategy.active_version), versions[0]
        )
    else:
        chosen = next((v for v in versions if v.id == version_id), None)
        if chosen is None:
            raise AppError("NOT_FOUND", f"Strategy version {version_id} not found", 404)
    return ok(
        VersionEnvelope(version=StrategyVersionOut.from_domain(chosen)),
        container.settings.version,
    )


@router.get("/internal/promotion-readiness", dependencies=[Depends(_require_service_key)])
async def internal_promotion_readiness(
    user_id: str = Query(min_length=1),
    strategy_id: str = Query(min_length=1),
    version_id: str = Query(min_length=1),
    run_id: str | None = Query(default=None),
    container: Container = Depends(get_container),
) -> SuccessResponse[PromotionReadinessOut]:
    result = await container.check_promotion_readiness.execute(
        user_id,
        strategy_id=strategy_id,
        version_id=version_id,
        run_id=run_id,
    )
    return ok(PromotionReadinessOut.from_domain(result), container.settings.version)


@router.post("/internal/evaluate", dependencies=[Depends(_require_service_key)])
async def internal_evaluate(
    body: InternalEvaluateIn,
    container: Container = Depends(get_container),
) -> SuccessResponse[EvaluateOut]:
    intents = await container.evaluate_version.execute(
        body.user_id,
        strategy_id=body.strategy_id,
        version_id=body.version_id,
        symbol=body.symbol,
        bars=[b.to_domain() for b in body.bars],
        open_positions=[p.to_domain() for p in body.open_positions],
    )
    return ok(
        EvaluateOut(intents=[OrderIntentOut.from_domain(i) for i in intents]),
        container.settings.version,
    )


@router.post("/internal/signals", dependencies=[Depends(_require_service_key)])
async def internal_signals(
    body: InternalSignalsIn,
    container: Container = Depends(get_container),
) -> SuccessResponse[InternalSignalsOut]:
    signals = await container.evaluate_version.signals_for_series(
        body.user_id,
        strategy_id=body.strategy_id,
        version_id=body.version_id,
        bars=[b.to_domain() for b in body.bars],
        params_override=body.params_override,
    )
    return ok(
        InternalSignalsOut(signals=[CausalSignalOut.from_domain(s) for s in signals]),
        container.settings.version,
    )


@router.get("/{strategy_id}")
async def get_strategy(
    strategy_id: str,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[StrategyDetailOut]:
    strategy, versions = await container.get_strategy.execute(user.id, strategy_id)
    out = StrategyDetailOut(
        strategy=StrategyOut.from_domain(strategy),
        versions=[StrategyVersionOut.from_domain(v) for v in versions],
    )
    return ok(out, container.settings.version)


@router.patch("/{strategy_id}/favorite", response_model=SuccessResponse[StrategyOut])
async def set_strategy_favorite(
    strategy_id: str,
    body: SetStrategyFavoriteIn,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[StrategyOut]:
    updated = await container.set_strategy_favorite.execute(
        user.id,
        strategy_id,
        is_favorite=body.is_favorite,
    )
    return ok(
        StrategyOut.from_domain(updated), container.settings.version, "Strategy favorite updated"
    )


@router.patch("/{strategy_id}/lock", response_model=SuccessResponse[StrategyOut])
async def set_strategy_lock(
    strategy_id: str,
    body: SetStrategyLockIn,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[StrategyOut]:
    updated = await container.set_strategy_lock.execute(
        user.id,
        strategy_id,
        is_locked=body.is_locked,
        reason=body.reason,
    )
    msg = "Strategy approved and locked" if updated.is_locked else "Strategy unlocked"
    return ok(StrategyOut.from_domain(updated), container.settings.version, msg)


@router.post("/{strategy_id}/versions", status_code=status.HTTP_201_CREATED)
async def add_version(
    strategy_id: str,
    body: AddVersionIn,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[VersionEnvelope]:
    version = await container.add_version.execute(
        user.id,
        strategy_id=strategy_id,
        params=body.params,
        definition=body.definition,
        notes=body.notes,
        risk_config=body.risk_config,
        execution_guards=body.execution_guards,
    )
    return ok(
        VersionEnvelope(version=StrategyVersionOut.from_domain(version)),
        container.settings.version,
        "Strategy version created",
    )


@router.get("/{strategy_id}/versions")
async def list_versions(
    strategy_id: str,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[list[StrategyVersionOut]]:
    _, versions = await container.get_strategy.execute(user.id, strategy_id)
    return ok(
        [StrategyVersionOut.from_domain(v) for v in versions],
        container.settings.version,
    )


@router.post("/{strategy_id}/versions/{version_id}/evaluate")
async def evaluate_version(
    strategy_id: str,
    version_id: str,
    body: EvaluateIn,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[EvaluateOut]:
    intents = await container.evaluate_version.execute(
        user.id,
        strategy_id=strategy_id,
        version_id=version_id,
        symbol=body.symbol,
        bars=[b.to_domain() for b in body.bars],
        open_positions=[p.to_domain() for p in body.open_positions],
    )
    return ok(
        EvaluateOut(intents=[OrderIntentOut.from_domain(i) for i in intents]),
        container.settings.version,
    )


@router.post(
    "/{strategy_id}/versions/{version_id}/promotion-readiness",
    response_model=SuccessResponse[PromotionReadinessOut],
)
async def check_promotion_readiness(
    strategy_id: str,
    version_id: str,
    run_id: str | None = Query(default=None),
    body: PromotionReadinessIn | None = Body(default=None),
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[PromotionReadinessOut]:
    resolved_run_id = run_id if run_id is not None else (body.run_id if body is not None else None)
    result = await container.check_promotion_readiness.execute(
        user.id,
        strategy_id=strategy_id,
        version_id=version_id,
        run_id=resolved_run_id,
    )
    return ok(PromotionReadinessOut.from_domain(result), container.settings.version)


@router.get(
    "/{strategy_id}/versions/{version_id}/export",
    response_model=SuccessResponse[StrategyConfigExportOut],
)
async def export_strategy_version(
    strategy_id: str,
    version_id: str,
    user: CurrentUser = Depends(get_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[StrategyConfigExportOut]:
    exported = await container.export_strategy_version.execute(
        user.id,
        strategy_id=strategy_id,
        version_id=version_id,
    )
    return ok(StrategyConfigExportOut.from_domain(exported), container.settings.version)
