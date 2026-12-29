"""HTTP routes for the backtester service."""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from typing import TypeVar

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Query, Request, Response, status
from fastapi.responses import JSONResponse

from backtester_service.adapters.inbound.http.dependencies import get_container
from backtester_service.adapters.inbound.http.schemas import (
    BacktestBatchDetailOut,
    BacktestBatchSummaryOut,
    BacktestRunDetailOut,
    BacktestRunSummaryOut,
    BatchEnvelope,
    CandleSymbolOut,
    CandleSyncStatusOut,
    CreateBacktestBatchIn,
    CreateBacktestRunIn,
    ImportCandlesIn,
    ImportCandlesOut,
    RigorRunEnvelope,
    RigorRunOut,
    RunBenchmarksOut,
    RunCostSensitivityOut,
    RunEnvelope,
    SetRunFavoriteIn,
    SimulatedTradeOut,
    SyncCandlesIn,
    SyncCandlesOut,
    TradeChartContextOut,
)
from backtester_service.bootstrap import Container
from backtester_service.domain.errors import DomainError
from trading_shared.auth import CurrentUser, current_user_dependency
from trading_shared.envelope import Page, PageParams, SuccessResponse, build_pagination, ok
from trading_shared.errors import AppError, render_error
from trading_shared.http import page_params

T = TypeVar("T")

router = APIRouter(prefix="/api/v1/backtester", tags=["backtester"])


def _current_user(request: Request) -> CurrentUser:
    secret = request.app.state.container.settings.jwt_secret_key.get_secret_value()
    return current_user_dependency(lambda: secret)(request.headers.get("authorization"))


def _require_service_key(request: Request) -> None:
    expected = request.app.state.container.settings.ingest_service_key.get_secret_value()
    given = request.headers.get("x-service-key", "")
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        raise AppError("FORBIDDEN", "A valid service key is required", status.HTTP_403_FORBIDDEN)


def _paginate(items: Sequence[T], params: PageParams) -> tuple[list[T], int]:
    start = (params.page - 1) * params.page_size
    return list(items[start : start + params.page_size]), len(items)


def register_backtester_error_mapping(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        return render_error(exc.http_status, exc.code, str(exc))


@router.post("/candles/import", status_code=201)
async def import_candles(
    body: ImportCandlesIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[ImportCandlesOut]:
    count = await container.import_candles_csv.execute(
        user.id,
        symbol=body.symbol,
        timeframe=body.timeframe,
        csv_content=body.csv_content,
    )
    return ok(
        ImportCandlesOut(
            symbol=body.symbol.strip().upper(),
            timeframe=body.timeframe.strip().upper(),
            candles_imported=count,
        ),
        container.settings.version,
        "Candles imported",
    )


@router.get("/candles/symbols")
async def list_candle_symbols(
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[CandleSymbolOut]]:
    rows = await container.list_candle_symbols.execute(user.id)
    paged, total = _paginate(rows, params)
    page = Page[CandleSymbolOut](
        items=[
            CandleSymbolOut(symbol=sym, timeframe=tf, count=cnt, first_time=first, last_time=last)
            for sym, tf, cnt, first, last in paged
        ],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.post("/candles/sync", status_code=202)
async def sync_candles_from_bridge(
    body: SyncCandlesIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[SyncCandlesOut]:
    result = await container.sync_candles_from_bridge.execute(
        user.id,
        symbol=body.symbol,
        timeframe=body.timeframe,
        start_date=body.start_date,
        end_date=body.end_date,
        account_ref=body.account_ref,
    )
    return ok(
        SyncCandlesOut(
            command_id=result["command_id"],
            account_ref=result["account_ref"],
            status=result["status"],
            symbol=result["symbol"],
            timeframe=result["timeframe"],
        ),
        container.settings.version,
        "Candle sync queued",
    )


@router.get("/candles/sync/{command_id}")
async def get_candle_sync_status(
    command_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[CandleSyncStatusOut]:
    result = await container.get_candle_sync_status.execute(user.id, command_id)
    return ok(
        CandleSyncStatusOut(
            command_id=result["command_id"],
            status=result["status"],
            message=result["message"],
            account_ref=result["account_ref"],
        ),
        container.settings.version,
    )


@router.post("/runs", status_code=202)
async def create_backtest_run(
    body: CreateBacktestRunIn,
    background_tasks: BackgroundTasks,
    response: Response,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[RunEnvelope]:
    run = await container.run_backtest.execute(
        user_id=user.id,
        strategy_id=body.strategy_id,
        version_id=body.strategy_version_id,
        symbol=body.symbol,
        timeframe=body.timeframe,
        initial_balance=body.initial_balance,
        spread_points=body.spread_points,
        commission_per_lot=body.commission_per_lot,
        slippage_points=body.slippage_points,
        start_date=body.start_date,
        end_date=body.end_date,
        risk_config=None if body.risk_config is None else body.risk_config.to_domain(),
        execution_guards=(
            None if body.execution_guards is None else body.execution_guards.to_domain()
        ),
        validation_config=(
            None if body.validation_config is None else body.validation_config.to_domain()
        ),
        symbol_spec=None if body.symbol_spec is None else body.symbol_spec.to_domain(),
        params_override=body.params_override,
    )
    if body.run_sync:
        run = await container.execute_job.execute(user.id, run.id)
        response.status_code = 201
    else:
        background_tasks.add_task(container.execute_job.execute, user.id, run.id)
    return ok(
        RunEnvelope(run=BacktestRunDetailOut.from_domain(run)),
        container.settings.version,
        "Backtest queued" if not body.run_sync else "Backtest completed",
    )


@router.get("/internal/runs/rigor", dependencies=[Depends(_require_service_key)])
async def get_internal_rigor_run(
    user_id: str = Query(min_length=1),
    strategy_id: str = Query(min_length=1),
    version_id: str = Query(min_length=1),
    run_id: str | None = Query(default=None),
    container: Container = Depends(get_container),
) -> SuccessResponse[RigorRunEnvelope]:
    summary = await container.get_rigor_run.execute(
        user_id,
        strategy_id,
        version_id,
        run_id=run_id,
    )
    return ok(
        RigorRunEnvelope(run=None if summary is None else RigorRunOut(**summary)),
        container.settings.version,
    )


@router.get("/internal/runs/{run_id}", dependencies=[Depends(_require_service_key)])
async def get_internal_run_detail(
    run_id: str,
    user_id: str = Query(min_length=1),
    container: Container = Depends(get_container),
) -> SuccessResponse[RunEnvelope]:
    run = await container.get_run.execute(user_id, run_id)
    return ok(RunEnvelope(run=BacktestRunDetailOut.from_domain(run)), container.settings.version)


@router.get("/runs")
async def list_runs(
    params: PageParams = Depends(page_params),
    favorites_only: bool = Query(default=False),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[BacktestRunSummaryOut]]:
    runs = await container.list_runs.execute(user.id, favorites_only=favorites_only)
    paged, total = _paginate(runs, params)
    page = Page[BacktestRunSummaryOut](
        items=[BacktestRunSummaryOut.from_domain(r) for r in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.patch("/runs/{run_id}/favorite")
async def set_run_favorite(
    run_id: str,
    body: SetRunFavoriteIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[RunEnvelope]:
    run = await container.set_run_favorite.execute(user.id, run_id, body.is_favorite)
    return ok(RunEnvelope(run=BacktestRunDetailOut.from_domain(run)), container.settings.version)


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[RunEnvelope]:
    run = await container.get_run.execute(user.id, run_id)
    return ok(RunEnvelope(run=BacktestRunDetailOut.from_domain(run)), container.settings.version)


@router.get("/runs/{run_id}/trades")
async def list_run_trades(
    run_id: str,
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[SimulatedTradeOut]]:
    paged, total = await container.list_run_trades.execute_page(
        user.id,
        run_id,
        page=params.page,
        page_size=params.page_size,
    )
    page = Page[SimulatedTradeOut](
        items=[SimulatedTradeOut.from_domain(t) for t in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/runs/{run_id}/benchmarks")
async def get_run_benchmarks(
    run_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[RunBenchmarksOut]:
    bundle = await container.get_run_benchmarks.execute(user.id, run_id)
    return ok(RunBenchmarksOut.from_domain(bundle), container.settings.version)


@router.get("/runs/{run_id}/cost-sensitivity")
async def get_run_cost_sensitivity(
    run_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[RunCostSensitivityOut]:
    bundle = await container.get_run_cost_sensitivity.execute(user.id, run_id)
    return ok(RunCostSensitivityOut.from_domain(bundle), container.settings.version)


@router.get("/runs/{run_id}/trades/{trade_number}/context")
async def get_trade_context(
    run_id: str,
    trade_number: int,
    bars_before: int = Query(default=60, ge=1, le=120),
    bars_after: int = Query(default=30, ge=1, le=80),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[TradeChartContextOut]:
    ctx = await container.get_trade_context.execute(
        user.id,
        run_id,
        trade_number,
        bars_before=bars_before,
        bars_after=bars_after,
    )
    return ok(TradeChartContextOut.from_domain(ctx), container.settings.version)


@router.post("/batches", status_code=202)
async def create_backtest_batch(
    body: CreateBacktestBatchIn,
    background_tasks: BackgroundTasks,
    response: Response,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[BatchEnvelope]:
    per_symbol_specs = (
        {sym: spec.to_domain() for sym, spec in body.per_symbol_specs.items()}
        if body.per_symbol_specs
        else None
    )
    batch = await container.create_batch.execute(
        user_id=user.id,
        strategy_id=body.strategy_id,
        version_id=body.strategy_version_id,
        symbols=body.symbols,
        timeframe=body.timeframe,
        initial_balance=body.initial_balance,
        spread_points=body.spread_points,
        commission_per_lot=body.commission_per_lot,
        slippage_points=body.slippage_points,
        start_date=body.start_date,
        end_date=body.end_date,
        risk_config=None if body.risk_config is None else body.risk_config.to_domain(),
        execution_guards=(
            None if body.execution_guards is None else body.execution_guards.to_domain()
        ),
        validation_config=(
            None if body.validation_config is None else body.validation_config.to_domain()
        ),
        per_symbol_specs=per_symbol_specs,
        params_override=body.params_override,
    )
    if body.run_sync:
        executed = await container.execute_batch.execute(user.id, batch.id)
        if executed is not None:
            batch = executed
        response.status_code = 201
    else:
        background_tasks.add_task(container.execute_batch.execute, user.id, batch.id)
    return ok(
        BatchEnvelope(batch=BacktestBatchDetailOut.from_domain(batch)),
        container.settings.version,
        "Multi-market backtest queued" if not body.run_sync else "Multi-market backtest completed",
    )


@router.get("/batches")
async def list_batches(
    params: PageParams = Depends(page_params),
    strategy_id: str | None = Query(default=None),
    favorites_only: bool = Query(default=False),
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[Page[BacktestBatchSummaryOut]]:
    batches = await container.list_batches.execute(
        user.id,
        strategy_id=strategy_id,
        favorites_only=favorites_only,
    )
    paged, total = _paginate(batches, params)
    page = Page[BacktestBatchSummaryOut](
        items=[BacktestBatchSummaryOut.from_domain(b) for b in paged],
        pagination=build_pagination(params.page, params.page_size, total),
    )
    return ok(page, container.settings.version)


@router.get("/batches/{batch_id}")
async def get_batch(
    batch_id: str,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[BatchEnvelope]:
    batch = await container.get_batch.execute(user.id, batch_id)
    return ok(
        BatchEnvelope(batch=BacktestBatchDetailOut.from_domain(batch)),
        container.settings.version,
    )


@router.patch("/batches/{batch_id}/favorite")
async def set_batch_favorite(
    batch_id: str,
    body: SetRunFavoriteIn,
    user: CurrentUser = Depends(_current_user),
    container: Container = Depends(get_container),
) -> SuccessResponse[BatchEnvelope]:
    batch = await container.set_batch_favorite.execute(user.id, batch_id, body.is_favorite)
    return ok(
        BatchEnvelope(batch=BacktestBatchDetailOut.from_domain(batch)),
        container.settings.version,
    )
