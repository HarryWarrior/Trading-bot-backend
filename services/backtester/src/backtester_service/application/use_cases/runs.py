"""Backtest orchestration use cases: submit, execute with lease, benchmarks, cost, context."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from backtester_service.application.ports.gateways import (
    Clock,
    IdGenerator,
    MarketDataSource,
    StrategyGateway,
)
from backtester_service.application.ports.repositories import (
    BacktestBenchmarkRepository,
    BacktestRepository,
    BacktestTradeRepository,
    CandleRepository,
)
from backtester_service.domain.benchmarks import (
    compute_benchmark_suite,
    compute_cost_sensitivity,
    compute_period_stability,
)
from backtester_service.domain.context import build_trade_chart_context
from backtester_service.domain.errors import (
    BacktestNotFound,
    BacktestTradeNotFound,
    InvalidBacktestRequest,
)
from backtester_service.domain.integrity import OhlcvIntegrityValidator
from backtester_service.domain.metrics import compute_risk_metrics, select_representative_picks
from backtester_service.domain.models import (
    BacktestConfig,
    BacktestRun,
    ExecutionGuards,
    RiskConfig,
    RunAnalysisBundle,
    RunStatus,
    SimulatedTrade,
    SymbolSpecOverride,
    TradeChartContext,
    ValidationConfig,
)
from backtester_service.domain.reconcile import reconcile_backtest_accounting
from backtester_service.domain.simulator import run_causal_simulation

logger = logging.getLogger(__name__)

_BARS_PER_YEAR_MAP = {
    "M1": 252 * 1440,
    "M5": 252 * 288,
    "M15": 252 * 96,
    "M30": 252 * 48,
    "H1": 252 * 24,
    "H4": 252 * 6,
    "D1": 252,
}


def _opt_dec(val: Any) -> Decimal | None:
    return None if val is None else Decimal(str(val))


def _parse_risk_config_dict(raw: dict[str, Any]) -> RiskConfig:
    sl_mode = raw.get("sl_mode", "atr_multiple")
    sl_atr = _opt_dec(raw.get("sl_atr_mult"))
    if sl_mode == "atr_multiple" and sl_atr is None:
        sl_atr = Decimal("1.5")
    tp_mode = raw.get("tp_mode", "rr_multiple")
    target_rr = _opt_dec(raw.get("target_rr"))
    if tp_mode == "rr_multiple" and target_rr is None:
        target_rr = Decimal("2.0")
    sizing_mode = raw.get("sizing_mode", "fixed_lots")
    fixed_lots = _opt_dec(raw.get("fixed_lots"))
    if sizing_mode == "fixed_lots" and fixed_lots is None:
        fixed_lots = Decimal("0.10")
    return RiskConfig(
        sl_mode=sl_mode,
        sl_atr_mult=sl_atr,
        sl_pips=_opt_dec(raw.get("sl_pips")),
        tp_mode=tp_mode,
        target_rr=target_rr,
        tp_atr_mult=_opt_dec(raw.get("tp_atr_mult")),
        tp_pips=_opt_dec(raw.get("tp_pips")),
        sizing_mode=sizing_mode,
        fixed_lots=fixed_lots,
        risk_pct=_opt_dec(raw.get("risk_pct")),
        risk_usd=_opt_dec(raw.get("risk_usd")),
        be_trigger_r=_opt_dec(raw.get("be_trigger_r")),
        be_offset_pips=_opt_dec(raw.get("be_offset_pips")) or Decimal("0"),
        trail_mode=raw.get("trail_mode", "none"),
        trail_atr_mult=_opt_dec(raw.get("trail_atr_mult")),
        trail_r_mult=_opt_dec(raw.get("trail_r_mult")),
    )


def _parse_execution_guards_dict(raw: dict[str, Any]) -> ExecutionGuards:
    ratio = _opt_dec(raw.get("max_spread_to_sl_ratio"))
    return ExecutionGuards(
        session_start_utc=raw.get("session_start_utc"),
        session_end_utc=raw.get("session_end_utc"),
        max_spread_pips=_opt_dec(raw.get("max_spread_pips")),
        max_spread_to_sl_ratio=ratio if ratio is not None else Decimal("0.15"),
    )


class RunBacktest:
    def __init__(
        self,
        runs: BacktestRepository,
        strategies: StrategyGateway,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._runs = runs
        self._strategies = strategies
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        *,
        user_id: str,
        strategy_id: str,
        version_id: str | None,
        symbol: str,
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
        symbol_spec: SymbolSpecOverride | None = None,
        params_override: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> BacktestRun:
        clean_symbol = symbol.strip().upper()
        clean_tf = timeframe.strip().upper()
        if not clean_symbol or not clean_tf:
            raise InvalidBacktestRequest("symbol and timeframe are required")
        if initial_balance <= 0:
            raise InvalidBacktestRequest("initial_balance must be positive")

        if validation_config is not None and validation_config.missing_fill_policy not in (
            "none",
            "ffill",
        ):
            raise InvalidBacktestRequest(
                f"Invalid missing_fill_policy {validation_config.missing_fill_policy!r}"
            )

        resolved = await self._strategies.resolve_version(user_id, strategy_id, version_id)
        strategy_kind = resolved.get("kind") or (
            "custom_dsl" if resolved.get("definition") is not None else "template"
        )
        definition_sha256 = resolved.get("definition_sha256")
        if risk_config is None and isinstance(resolved.get("risk_config"), dict):
            risk_config = _parse_risk_config_dict(resolved["risk_config"])
        if execution_guards is None and isinstance(resolved.get("execution_guards"), dict):
            execution_guards = _parse_execution_guards_dict(resolved["execution_guards"])

        warnings: list[str] = []
        if execution_guards is not None:
            if execution_guards.max_spread_to_sl_ratio <= Decimal(
                "0"
            ) or execution_guards.max_spread_to_sl_ratio > Decimal("0.25"):
                raise InvalidBacktestRequest("max_spread_to_sl_ratio must be > 0 and <= 0.25")
            if execution_guards.max_spread_to_sl_ratio > Decimal("0.15"):
                warnings.append(
                    f"max_spread_to_sl_ratio ({execution_guards.max_spread_to_sl_ratio}) "
                    "exceeds recommended 0.15 threshold"
                )

        merged_params = {**dict(resolved.get("params", {})), **dict(params_override or {})}
        now = self._clock.now()
        run = BacktestRun(
            id=self._ids.new_id(),
            user_id=user_id,
            strategy_id=resolved.get("strategy_id", strategy_id),
            strategy_version_id=resolved["id"],
            template_key=resolved.get("template_key"),
            params=merged_params,
            symbol=clean_symbol,
            timeframe=clean_tf,
            initial_balance=initial_balance,
            spread_points=spread_points,
            commission_per_lot=commission_per_lot,
            slippage_points=slippage_points,
            status=RunStatus.PENDING,
            progress_pct=0,
            created_at=now,
            updated_at=now,
            strategy_kind=strategy_kind,
            definition_sha256=definition_sha256,
            start_date=start_date,
            end_date=end_date,
            risk_config=risk_config,
            execution_guards=execution_guards,
            validation_config=validation_config,
            symbol_spec=symbol_spec,
            validation_mode=(
                validation_config.validation_mode if validation_config is not None else "single"
            ),
            warnings=warnings,
            batch_id=batch_id,
        )
        await self._runs.create_run(run)
        return run


class ExecuteBacktestJob:
    def __init__(
        self,
        runs: BacktestRepository,
        candles: CandleRepository,
        market_source: MarketDataSource,
        strategies: StrategyGateway,
        clock: Clock,
        *,
        trades_repo: BacktestTradeRepository | None = None,
        benchmarks_repo: BacktestBenchmarkRepository | None = None,
        sync_poll_interval: float = 1.5,
        sync_timeout_seconds: float = 45.0,
    ) -> None:
        self._runs = runs
        self._candles = candles
        self._market_source = market_source
        self._strategies = strategies
        self._clock = clock
        self._trades_repo = trades_repo
        self._benchmarks_repo = benchmarks_repo
        self._sync_poll_interval = sync_poll_interval
        self._sync_timeout_seconds = sync_timeout_seconds
        self._integrity_validator = OhlcvIntegrityValidator()

    async def _fetch_and_cache(
        self,
        user_id: str,
        symbol: str,
        timeframe: str,
        start: datetime | None,
        end: datetime | None,
    ) -> None:
        try:
            fetched = await self._market_source.load_candles(
                user_id,
                symbol=symbol,
                timeframe=timeframe,
                start=start,
                end=end,
            )
        except Exception as exc:
            logger.warning(
                "Unable to refresh %s %s candles from market source for user %s: %s",
                symbol,
                timeframe,
                user_id,
                exc,
            )
            fetched = []
        if fetched:
            await self._candles.upsert_candles(user_id, symbol, timeframe, fetched)

    async def _auto_sync_missing_history(
        self,
        user_id: str,
        run_id: str,
        owner: str,
        leased: BacktestRun,
    ) -> None:
        assert leased.start_date is not None
        await self._runs.update_progress(user_id, run_id, owner, 15, self._clock.now())
        sync_end = leased.end_date or self._clock.now()
        sync_info = None
        if leased.start_date < sync_end:
            try:
                sync_info = await self._market_source.request_candle_sync(
                    user_id,
                    symbol=leased.symbol,
                    timeframe=leased.timeframe,
                    start=leased.start_date,
                    end=sync_end,
                )
            except Exception as exc:
                logger.info(
                    "Auto-sync skipped for %s %s (user %s): %s",
                    leased.symbol,
                    leased.timeframe,
                    user_id,
                    exc,
                )
                sync_info = None

        if sync_info and sync_info.get("command_id"):
            terminal_statuses = {
                "ACKED_DONE",
                "ACKED_REJECTED",
                "EXPIRED",
                "AMBIGUOUS_TIMEOUT",
            }
            status = str(sync_info.get("status", ""))
            elapsed = 0.0
            try:
                while status not in terminal_statuses and elapsed < self._sync_timeout_seconds:
                    await asyncio.sleep(self._sync_poll_interval)
                    elapsed += self._sync_poll_interval
                    status_info = await self._market_source.get_candle_sync_status(
                        user_id, str(sync_info["command_id"])
                    )
                    status = str(status_info.get("status", ""))
            except Exception as exc:
                logger.warning(
                    "Auto-sync polling interrupted for %s %s (command %s): %s",
                    leased.symbol,
                    leased.timeframe,
                    sync_info.get("command_id"),
                    exc,
                )

        await self._runs.update_progress(user_id, run_id, owner, 30, self._clock.now())
        if sync_info is not None:
            await self._fetch_and_cache(
                user_id,
                leased.symbol,
                leased.timeframe,
                leased.start_date,
                leased.end_date,
            )

    async def execute(self, user_id: str, run_id: str, owner: str = "worker") -> BacktestRun:
        existing = await self._runs.get_run(user_id, run_id)
        if existing is None:
            raise BacktestNotFound(run_id)
        if existing.status == RunStatus.COMPLETED:
            return existing

        now = self._clock.now()
        leased = await self._runs.acquire_lease(user_id, run_id, owner, now, lease_seconds=120)
        if leased is None:
            current = await self._runs.get_run(user_id, run_id)
            assert current is not None
            return current

        try:
            await self._fetch_and_cache(
                user_id,
                leased.symbol,
                leased.timeframe,
                leased.start_date,
                leased.end_date,
            )
            bars = await self._candles.list_candles(
                user_id,
                leased.symbol,
                leased.timeframe,
                start=leased.start_date,
                end=leased.end_date,
            )
            if leased.start_date is not None and (
                not bars or bars[0].time > leased.start_date + timedelta(days=3)
            ):
                await self._auto_sync_missing_history(user_id, run_id, owner, leased)
                bars = await self._candles.list_candles(
                    user_id,
                    leased.symbol,
                    leased.timeframe,
                    start=leased.start_date,
                    end=leased.end_date,
                )
            if len(bars) < 2:
                failed = await self._runs.mark_failed(
                    user_id,
                    run_id,
                    f"Insufficient candles for {leased.symbol} {leased.timeframe} (need >= 2, got {len(bars)})",
                    self._clock.now(),
                )
                assert failed is not None
                return failed

            val_cfg = leased.validation_config or ValidationConfig()
            integrity, prepared_bars = self._integrity_validator.validate_and_prepare(
                bars,
                leased.timeframe,
                missing_fill_policy=val_cfg.missing_fill_policy,
            )
            if not integrity.passed or len(prepared_bars) < 2:
                if self._benchmarks_repo is not None:
                    await self._benchmarks_repo.save_benchmarks(
                        user_id,
                        leased.id,
                        RunAnalysisBundle(run_id=leased.id, data_integrity=integrity),
                    )
                failed = await self._runs.mark_failed(
                    user_id,
                    run_id,
                    f"OHLCV integrity check failed for {leased.symbol} {leased.timeframe}",
                    self._clock.now(),
                )
                assert failed is not None
                return replace(
                    failed,
                    data_integrity_passed=False,
                    data_integrity=integrity,
                )

            await self._runs.update_progress(user_id, run_id, owner, 40, self._clock.now())
            signals = await self._strategies.compute_signals(
                user_id,
                leased.strategy_id,
                leased.strategy_version_id,
                prepared_bars,
                params_override=leased.params or None,
            )
            await self._runs.update_progress(user_id, run_id, owner, 65, self._clock.now())

            cfg = BacktestConfig(
                symbol=leased.symbol,
                timeframe=leased.timeframe,
                initial_balance=leased.initial_balance,
                spread_points=leased.spread_points,
                slippage_points=leased.slippage_points,
                commission_per_lot=leased.commission_per_lot,
                risk_config=leased.risk_config,
                execution_guards=leased.execution_guards,
                symbol_spec=leased.symbol_spec,
            )
            sim = run_causal_simulation(prepared_bars, signals, cfg)
            report = reconcile_backtest_accounting(
                initial_balance=leased.initial_balance,
                trades=sim.trades,
                equity_curve=sim.equity_curve,
                actual_final_balance=sim.final_balance,
            )
            bars_per_year = _BARS_PER_YEAR_MAP.get(leased.timeframe.upper(), 252 * 96)
            metrics = compute_risk_metrics(
                leased.initial_balance,
                sim.equity_curve,
                sim.trades,
                bars_per_year=bars_per_year,
                total_swap_usd=sim.total_swap_usd,
                skipped_risk_too_small_count=sim.skipped_risk_too_small_count,
                spread_blocked_count=sim.spread_blocked_count,
                exposure_pct=sim.exposure_pct,
            )
            picks = select_representative_picks(sim.trades)
            await self._runs.update_progress(user_id, run_id, owner, 80, self._clock.now())

            benchmark_suite = compute_benchmark_suite(
                bars=prepared_bars,
                config=cfg,
                strategy_result=sim,
                strategy_metrics=metrics,
                benchmark_config=val_cfg.benchmark_config,
                bars_per_year=bars_per_year,
            )
            cost_sensitivity = compute_cost_sensitivity(
                bars=prepared_bars,
                signals=signals,
                config=cfg,
                multipliers=val_cfg.cost_sweep_multipliers,
                bars_per_year=bars_per_year,
            )
            period_stability, is_metrics, oos_metrics = compute_period_stability(
                bars=prepared_bars,
                signals=signals,
                config=cfg,
                validation_config=val_cfg,
                bars_per_year=bars_per_year,
            )

            if self._trades_repo is not None:
                await self._trades_repo.replace_run_trades(user_id, leased.id, sim.trades)
            if self._benchmarks_repo is not None:
                await self._benchmarks_repo.save_benchmarks(
                    user_id,
                    leased.id,
                    RunAnalysisBundle(
                        run_id=leased.id,
                        data_integrity=integrity,
                        benchmark_suite=benchmark_suite,
                        cost_sensitivity=cost_sensitivity,
                        period_stability=period_stability,
                    ),
                )

            done_at = self._clock.now()
            completed = replace(
                leased,
                status=RunStatus.COMPLETED,
                progress_pct=100,
                ambiguous_bars_count=sim.ambiguous_bars_count,
                reconciliation_ok=report.ok,
                reconciliation_delta=report.delta,
                metrics=metrics,
                equity_curve=sim.equity_curve,
                trades=sim.trades,
                lease_owner=None,
                lease_expires_at=None,
                completed_at=done_at,
                updated_at=done_at,
                validation_mode=val_cfg.validation_mode,
                data_integrity_passed=integrity.passed,
                data_integrity=integrity,
                representative_picks=picks,
                is_metrics=is_metrics,
                oos_metrics=oos_metrics,
            )
            await self._runs.save_result(user_id, completed)
            return completed
        except Exception as exc:
            failed = await self._runs.mark_failed(user_id, run_id, str(exc), self._clock.now())
            if failed is not None:
                return failed
            raise


class ListRuns:
    def __init__(self, runs: BacktestRepository) -> None:
        self._runs = runs

    async def execute(self, user_id: str, *, favorites_only: bool = False) -> list[BacktestRun]:
        return await self._runs.list_runs(user_id, favorites_only=favorites_only)


class SetRunFavorite:
    def __init__(self, runs: BacktestRepository) -> None:
        self._runs = runs

    async def execute(self, user_id: str, run_id: str, is_favorite: bool) -> BacktestRun:
        updated = await self._runs.set_favorite(user_id, run_id, is_favorite)
        if updated is None:
            raise BacktestNotFound(run_id)
        return updated


class GetRun:
    def __init__(self, runs: BacktestRepository) -> None:
        self._runs = runs

    async def execute(self, user_id: str, run_id: str) -> BacktestRun:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        return run


class ListRunTrades:
    def __init__(
        self,
        runs: BacktestRepository,
        trades_repo: BacktestTradeRepository | None = None,
    ) -> None:
        self._runs = runs
        self._trades_repo = trades_repo

    async def execute(self, user_id: str, run_id: str) -> list[SimulatedTrade]:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        if self._trades_repo is not None:
            stored = await self._trades_repo.list_run_trades(user_id, run_id)
            if stored:
                return stored
        return list(run.trades)

    async def execute_page(
        self, user_id: str, run_id: str, *, page: int, page_size: int
    ) -> tuple[list[SimulatedTrade], int]:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        if self._trades_repo is not None:
            items, total = await self._trades_repo.list_run_trades_page(
                user_id, run_id, page=page, page_size=page_size
            )
            if total > 0:
                return items, total
        start = (page - 1) * page_size
        return list(run.trades[start : start + page_size]), len(run.trades)


class GetRunBenchmarks:
    def __init__(
        self,
        runs: BacktestRepository,
        benchmarks_repo: BacktestBenchmarkRepository,
    ) -> None:
        self._runs = runs
        self._benchmarks_repo = benchmarks_repo

    async def execute(self, user_id: str, run_id: str) -> RunAnalysisBundle:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        bundle = await self._benchmarks_repo.get_benchmarks(user_id, run_id)
        if bundle is None:
            return RunAnalysisBundle(run_id=run_id, data_integrity=run.data_integrity)
        return bundle


class GetRunCostSensitivity:
    def __init__(
        self,
        runs: BacktestRepository,
        benchmarks_repo: BacktestBenchmarkRepository,
    ) -> None:
        self._runs = runs
        self._benchmarks_repo = benchmarks_repo

    async def execute(self, user_id: str, run_id: str) -> RunAnalysisBundle:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        bundle = await self._benchmarks_repo.get_benchmarks(user_id, run_id)
        if bundle is None:
            return RunAnalysisBundle(run_id=run_id)
        return bundle


class GetTradeContext:
    def __init__(
        self,
        runs: BacktestRepository,
        trades_repo: BacktestTradeRepository,
        candles: CandleRepository,
    ) -> None:
        self._runs = runs
        self._trades_repo = trades_repo
        self._candles = candles
        self._integrity_validator = OhlcvIntegrityValidator()

    async def execute(
        self,
        user_id: str,
        run_id: str,
        trade_number: int,
        *,
        bars_before: int = 60,
        bars_after: int = 30,
    ) -> TradeChartContext:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        trade = await self._trades_repo.get_trade(user_id, run_id, trade_number)
        if trade is None:
            trade = next((t for t in run.trades if t.trade_number == trade_number), None)
        if trade is None:
            raise BacktestTradeNotFound(run_id, trade_number)

        bars = await self._candles.list_candles(
            user_id,
            run.symbol,
            run.timeframe,
            start=run.start_date,
            end=run.end_date,
        )
        fill_policy = (
            run.validation_config.missing_fill_policy
            if run.validation_config is not None
            else "none"
        )
        if bars and fill_policy == "ffill":
            _, bars = self._integrity_validator.validate_and_prepare(
                bars,
                run.timeframe,
                missing_fill_policy="ffill",
            )
        return build_trade_chart_context(
            bars,
            trade,
            bars_before=bars_before,
            bars_after=bars_after,
            max_bars=200,
        )


class GetRigorRunForVersion:
    def __init__(
        self,
        runs: BacktestRepository,
        benchmarks_repo: BacktestBenchmarkRepository | None = None,
    ) -> None:
        self._runs = runs
        self._benchmarks_repo = benchmarks_repo

    async def execute(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        *,
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        chosen: BacktestRun | None = None
        if run_id is not None:
            candidate = await self._runs.get_run(user_id, run_id)
            if (
                candidate is not None
                and candidate.strategy_id == strategy_id
                and candidate.strategy_version_id == version_id
                and candidate.status == RunStatus.COMPLETED
            ):
                chosen = candidate
        else:
            all_runs = await self._runs.list_runs(user_id)
            matching = [
                r
                for r in all_runs
                if r.strategy_id == strategy_id
                and r.strategy_version_id == version_id
                and r.status == RunStatus.COMPLETED
            ]
            if matching:
                matching.sort(
                    key=lambda r: (r.completed_at or r.created_at, r.id),
                    reverse=True,
                )
                chosen = matching[0]

        if chosen is None:
            return None

        bundle = (
            await self._benchmarks_repo.get_benchmarks(user_id, chosen.id)
            if self._benchmarks_repo is not None
            else None
        )
        return {
            "run_id": chosen.id,
            "strategy_id": chosen.strategy_id,
            "strategy_version_id": chosen.strategy_version_id,
            "strategy_kind": chosen.strategy_kind,
            "definition_sha256": chosen.definition_sha256,
            "status": chosen.status.value,
            "validation_mode": chosen.validation_mode,
            "data_integrity_passed": bool(chosen.data_integrity_passed),
            "has_benchmark_suite": bool(bundle is not None and bundle.benchmark_suite is not None),
            "has_period_stability": bool(
                bundle is not None and bundle.period_stability is not None
            ),
            "cost_sensitivity_multipliers": (
                [float(pt.multiplier) for pt in bundle.cost_sensitivity.points]
                if (bundle is not None and bundle.cost_sensitivity is not None)
                else []
            ),
        }
