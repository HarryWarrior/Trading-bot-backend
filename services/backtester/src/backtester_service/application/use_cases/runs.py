"""Backtest orchestration use cases: submit, execute with lease, list, get, trades."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from backtester_service.application.ports.gateways import (
    Clock,
    IdGenerator,
    MarketDataSource,
    StrategyGateway,
)
from backtester_service.application.ports.repositories import BacktestRepository, CandleRepository
from backtester_service.domain.errors import BacktestNotFound, InvalidBacktestRequest
from backtester_service.domain.metrics import compute_risk_metrics
from backtester_service.domain.models import BacktestConfig, BacktestRun, RunStatus, SimulatedTrade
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
    ) -> BacktestRun:
        clean_symbol = symbol.strip().upper()
        clean_tf = timeframe.strip().upper()
        if not clean_symbol or not clean_tf:
            raise InvalidBacktestRequest("symbol and timeframe are required")
        if initial_balance <= 0:
            raise InvalidBacktestRequest("initial_balance must be positive")
        resolved = await self._strategies.resolve_version(user_id, strategy_id, version_id)
        now = self._clock.now()
        run = BacktestRun(
            id=self._ids.new_id(),
            user_id=user_id,
            strategy_id=resolved.get("strategy_id", strategy_id),
            strategy_version_id=resolved["id"],
            template_key=resolved["template_key"],
            params=dict(resolved.get("params", {})),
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
            start_date=start_date,
            end_date=end_date,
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
        sync_poll_interval: float = 1.5,
        sync_timeout_seconds: float = 45.0,
    ) -> None:
        self._runs = runs
        self._candles = candles
        self._market_source = market_source
        self._strategies = strategies
        self._clock = clock
        self._sync_poll_interval = sync_poll_interval
        self._sync_timeout_seconds = sync_timeout_seconds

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

            await self._runs.update_progress(user_id, run_id, owner, 40, self._clock.now())
            signals = await self._strategies.compute_signals(
                user_id, leased.strategy_id, leased.strategy_version_id, bars
            )
            await self._runs.update_progress(user_id, run_id, owner, 70, self._clock.now())

            cfg = BacktestConfig(
                symbol=leased.symbol,
                timeframe=leased.timeframe,
                initial_balance=leased.initial_balance,
                spread_points=leased.spread_points,
                slippage_points=leased.slippage_points,
                commission_per_lot=leased.commission_per_lot,
            )
            sim = run_causal_simulation(bars, signals, cfg)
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

    async def execute(self, user_id: str) -> list[BacktestRun]:
        return await self._runs.list_runs(user_id)


class GetRun:
    def __init__(self, runs: BacktestRepository) -> None:
        self._runs = runs

    async def execute(self, user_id: str, run_id: str) -> BacktestRun:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        return run


class ListRunTrades:
    def __init__(self, runs: BacktestRepository) -> None:
        self._runs = runs

    async def execute(self, user_id: str, run_id: str) -> list[SimulatedTrade]:
        run = await self._runs.get_run(user_id, run_id)
        if run is None:
            raise BacktestNotFound(run_id)
        return list(run.trades)
