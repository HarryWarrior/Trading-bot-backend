"""Multi-market backtest batch orchestration use cases (Spec 020)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from backtester_service.application.ports.gateways import Clock, IdGenerator, StrategyGateway
from backtester_service.application.ports.repositories import (
    BacktestBatchRepository,
    BacktestRepository,
)
from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest
from backtester_service.domain.batch_metrics import compute_batch_aggregate, evaluate_symbol_pass
from backtester_service.domain.errors import BacktestBatchNotFound, InvalidBacktestRequest
from backtester_service.domain.models import (
    BacktestBatch,
    BacktestRun,
    BatchStatus,
    BatchSymbolItem,
    EquityPoint,
    ExecutionGuards,
    RiskConfig,
    RunStatus,
    SymbolSpec,
    SymbolSpecOverride,
    ValidationConfig,
)

logger = logging.getLogger(__name__)

MAX_BATCH_SYMBOLS = 20
_QUANT_2 = Decimal("0.01")
_HUNDRED = Decimal("100")


def _build_symbol_item(
    symbol: str,
    run: BacktestRun | None,
    run_id: str,
    spec_source: Literal["override", "default"],
) -> BatchSymbolItem:
    asset_class = SymbolSpec.classify_asset_class(symbol)
    if run is None:
        return BatchSymbolItem(
            symbol=symbol,
            run_id=run_id,
            asset_class=asset_class,
            spec_source=spec_source,
            status=RunStatus.FAILED,
            error_message="Child backtest run not found",
        )
    metrics = run.metrics
    return_pct: Decimal | None = None
    if metrics is not None and run.initial_balance > Decimal("0"):
        return_pct = ((metrics.net_profit / run.initial_balance) * _HUNDRED).quantize(
            _QUANT_2, rounding=ROUND_HALF_UP
        )
    return BatchSymbolItem(
        symbol=symbol,
        run_id=run.id,
        asset_class=asset_class,
        spec_source=spec_source,
        status=run.status,
        error_message=run.error_message,
        net_profit=metrics.net_profit if metrics is not None else None,
        return_pct=return_pct,
        profit_factor=metrics.profit_factor if metrics is not None else None,
        sharpe_ratio=metrics.sharpe_ratio if metrics is not None else None,
        max_drawdown_pct=metrics.max_drawdown_pct if metrics is not None else None,
        win_rate_pct=metrics.win_rate_pct if metrics is not None else None,
        expectancy_r=metrics.expectancy_r if metrics is not None else None,
        total_trades=metrics.total_trades if metrics is not None else 0,
        passed=evaluate_symbol_pass(metrics) if run.status == RunStatus.COMPLETED else False,
    )


class CreateBacktestBatch:
    def __init__(
        self,
        batches: BacktestBatchRepository,
        run_backtest: RunBacktest,
        strategies: StrategyGateway,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._batches = batches
        self._run_backtest = run_backtest
        self._strategies = strategies
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        *,
        user_id: str,
        strategy_id: str,
        version_id: str | None,
        symbols: list[str],
        timeframe: str,
        initial_balance: Decimal,
        spread_points: int = 12,
        commission_per_lot: Decimal = Decimal("7.00"),
        slippage_points: int = 2,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        risk_config: RiskConfig | None = None,
        execution_guards: ExecutionGuards | None = None,
        validation_config: ValidationConfig | None = None,
        per_symbol_specs: dict[str, SymbolSpecOverride] | None = None,
        params_override: dict[str, Any] | None = None,
    ) -> BacktestBatch:
        # Deduplicate preserving order
        clean_symbols: list[str] = []
        seen: set[str] = set()
        for raw in symbols:
            sym = raw.strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                clean_symbols.append(sym)

        if not clean_symbols:
            raise InvalidBacktestRequest("At least 1 symbol is required for a multi-market batch")
        if len(clean_symbols) > MAX_BATCH_SYMBOLS:
            raise InvalidBacktestRequest(
                f"A multi-market batch supports at most {MAX_BATCH_SYMBOLS} symbols"
            )
        clean_tf = timeframe.strip().upper()
        if not clean_tf:
            raise InvalidBacktestRequest("timeframe is required")
        if initial_balance <= Decimal("0"):
            raise InvalidBacktestRequest("initial_balance must be positive")

        resolved = await self._strategies.resolve_version(user_id, strategy_id, version_id)
        resolved_strategy_id = str(resolved.get("strategy_id", strategy_id))
        resolved_version_id = str(resolved["id"])
        strategy_name = str(
            resolved.get("strategy_name")
            or resolved.get("name")
            or resolved.get("template_key")
            or resolved_strategy_id
        )

        normalized_specs: dict[str, SymbolSpecOverride] = {
            k.strip().upper(): v for k, v in (per_symbol_specs or {}).items() if k.strip()
        }

        batch_id = self._ids.new_id()
        run_ids: dict[str, str] = {}
        spec_sources: dict[str, Literal["override", "default"]] = {}
        initial_items: list[BatchSymbolItem] = []

        for sym in clean_symbols:
            override = normalized_specs.get(sym)
            spec_source: Literal["override", "default"] = (
                "override" if override is not None else "default"
            )
            child_run = await self._run_backtest.execute(
                user_id=user_id,
                strategy_id=resolved_strategy_id,
                version_id=resolved_version_id,
                symbol=sym,
                timeframe=clean_tf,
                initial_balance=initial_balance,
                spread_points=spread_points,
                commission_per_lot=commission_per_lot,
                slippage_points=slippage_points,
                start_date=start_date,
                end_date=end_date,
                risk_config=risk_config,
                execution_guards=execution_guards,
                validation_config=validation_config,
                symbol_spec=override,
                params_override=params_override,
                batch_id=batch_id,
            )
            run_ids[sym] = child_run.id
            spec_sources[sym] = spec_source
            initial_items.append(_build_symbol_item(sym, child_run, child_run.id, spec_source))

        now = self._clock.now()
        batch = BacktestBatch(
            id=batch_id,
            user_id=user_id,
            strategy_id=resolved_strategy_id,
            strategy_version_id=resolved_version_id,
            strategy_name=strategy_name,
            timeframe=clean_tf,
            symbols=clean_symbols,
            run_ids=run_ids,
            spec_sources=spec_sources,
            initial_balance=initial_balance,
            status=BatchStatus.PENDING,
            created_at=now,
            updated_at=now,
            start_date=start_date,
            end_date=end_date,
            items=initial_items,
            aggregate=None,
        )
        await self._batches.create_batch(batch)
        return batch


class ExecuteBacktestBatch:
    def __init__(
        self,
        batches: BacktestBatchRepository,
        runs: BacktestRepository,
        execute_job: ExecuteBacktestJob,
        clock: Clock,
        *,
        max_concurrency: int = 2,
    ) -> None:
        self._batches = batches
        self._runs = runs
        self._execute_job = execute_job
        self._clock = clock
        self._max_concurrency = max(1, min(max_concurrency, 4))

    async def execute(self, user_id: str, batch_id: str) -> BacktestBatch | None:
        batch = await self._batches.get_batch(user_id, batch_id)
        if batch is None:
            return None

        started = self._clock.now()
        running_batch = replace(
            batch,
            status=BatchStatus.RUNNING,
            started_at=batch.started_at or started,
            updated_at=started,
        )
        await self._batches.update_batch(running_batch)

        sem = asyncio.Semaphore(self._max_concurrency)
        state_lock = asyncio.Lock()

        async def _refresh_progress() -> BacktestBatch:
            items: list[BatchSymbolItem] = []
            for sym in running_batch.symbols:
                rid = running_batch.run_ids[sym]
                run = await self._runs.get_run(user_id, rid)
                items.append(_build_symbol_item(sym, run, rid, running_batch.spec_sources[sym]))
            updated = replace(running_batch, items=items, updated_at=self._clock.now())
            await self._batches.update_batch(updated)
            return updated

        async def _run_one(sym: str) -> None:
            rid = running_batch.run_ids[sym]
            async with sem:
                try:
                    await self._execute_job.execute(user_id, rid)
                except (
                    Exception
                ) as exc:  # pragma: no cover - ExecuteBacktestJob catches domain errs
                    logger.exception("Child backtest failed for batch=%s symbol=%s", batch_id, sym)
                    await self._runs.mark_failed(user_id, rid, str(exc), self._clock.now())
            async with state_lock:
                await _refresh_progress()

        await asyncio.gather(*(_run_one(sym) for sym in running_batch.symbols))

        final_items: list[BatchSymbolItem] = []
        curves_by_symbol: dict[str, list[EquityPoint]] = {}
        for sym in running_batch.symbols:
            rid = running_batch.run_ids[sym]
            run = await self._runs.get_run(user_id, rid)
            final_items.append(_build_symbol_item(sym, run, rid, running_batch.spec_sources[sym]))
            if run is not None and run.status == RunStatus.COMPLETED:
                curves_by_symbol[sym] = list(run.equity_curve)

        aggregate = compute_batch_aggregate(
            final_items,
            curves_by_symbol,
            running_batch.initial_balance,
        )

        if aggregate.completed_symbols == 0:
            final_status = BatchStatus.FAILED
        elif aggregate.failed_symbols > 0:
            final_status = BatchStatus.PARTIAL_FAILED
        else:
            final_status = BatchStatus.COMPLETED

        done_at = self._clock.now()
        final_batch = replace(
            running_batch,
            status=final_status,
            items=final_items,
            aggregate=aggregate,
            completed_at=done_at,
            updated_at=done_at,
        )
        await self._batches.update_batch(final_batch)
        return final_batch


class ListBacktestBatches:
    def __init__(self, batches: BacktestBatchRepository) -> None:
        self._batches = batches

    async def execute(
        self,
        user_id: str,
        *,
        strategy_id: str | None = None,
        favorites_only: bool = False,
    ) -> list[BacktestBatch]:
        return await self._batches.list_batches(
            user_id, strategy_id=strategy_id, favorites_only=favorites_only
        )


class GetBacktestBatch:
    def __init__(self, batches: BacktestBatchRepository) -> None:
        self._batches = batches

    async def execute(self, user_id: str, batch_id: str) -> BacktestBatch:
        batch = await self._batches.get_batch(user_id, batch_id)
        if batch is None:
            raise BacktestBatchNotFound(batch_id)
        return batch


class SetBatchFavorite:
    def __init__(self, batches: BacktestBatchRepository) -> None:
        self._batches = batches

    async def execute(self, user_id: str, batch_id: str, is_favorite: bool) -> BacktestBatch:
        updated = await self._batches.set_favorite(user_id, batch_id, is_favorite)
        if updated is None:
            raise BacktestBatchNotFound(batch_id)
        return updated
