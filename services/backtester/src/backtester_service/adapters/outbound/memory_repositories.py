"""In-memory test doubles for backtester unit & isolated HTTP tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from backtester_service.domain.models import (
    BacktestBatch,
    BacktestRun,
    Bar,
    RunAnalysisBundle,
    RunStatus,
    SimulatedTrade,
)


class InMemoryBacktestRepository:
    def __init__(self) -> None:
        self.runs: dict[str, BacktestRun] = {}

    async def create_run(self, run: BacktestRun) -> None:
        self.runs[run.id] = run

    async def get_run(self, user_id: str, run_id: str) -> BacktestRun | None:
        run = self.runs.get(run_id)
        return run if run is not None and run.user_id == user_id else None

    async def list_runs(self, user_id: str, *, favorites_only: bool = False) -> list[BacktestRun]:
        mine = [
            r
            for r in self.runs.values()
            if r.user_id == user_id and (not favorites_only or r.is_favorite)
        ]
        mine.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        return mine

    async def set_favorite(
        self, user_id: str, run_id: str, is_favorite: bool
    ) -> BacktestRun | None:
        run = await self.get_run(user_id, run_id)
        if run is None:
            return None
        updated = replace(run, is_favorite=is_favorite, updated_at=datetime.now(UTC))
        self.runs[run.id] = updated
        return updated

    async def acquire_lease(
        self,
        user_id: str,
        run_id: str,
        owner: str,
        now: datetime,
        lease_seconds: int = 120,
    ) -> BacktestRun | None:
        run = await self.get_run(user_id, run_id)
        if run is None:
            return None
        lease_active = (
            run.status == RunStatus.RUNNING
            and run.lease_expires_at is not None
            and run.lease_expires_at > now
        )
        if run.status in (RunStatus.COMPLETED, RunStatus.FAILED) or lease_active:
            return None
        updated = replace(
            run,
            status=RunStatus.RUNNING,
            progress_pct=max(run.progress_pct, 10),
            lease_owner=owner,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            started_at=run.started_at or now,
            updated_at=now,
        )
        self.runs[run.id] = updated
        return updated

    async def update_progress(
        self, user_id: str, run_id: str, owner: str, progress_pct: int, now: datetime
    ) -> None:
        run = await self.get_run(user_id, run_id)
        if run is not None and run.lease_owner == owner:
            self.runs[run.id] = replace(run, progress_pct=progress_pct, updated_at=now)

    async def save_result(self, user_id: str, run: BacktestRun) -> None:
        if run.user_id == user_id:
            self.runs[run.id] = run

    async def mark_failed(
        self, user_id: str, run_id: str, error_message: str, now: datetime
    ) -> BacktestRun | None:
        run = await self.get_run(user_id, run_id)
        if run is None:
            return None
        failed = replace(
            run,
            status=RunStatus.FAILED,
            error_message=error_message,
            lease_owner=None,
            lease_expires_at=None,
            updated_at=now,
        )
        self.runs[run.id] = failed
        return failed


class InMemoryCandleRepository:
    def __init__(self) -> None:
        self.bars: dict[tuple[str, str, str, datetime], Bar] = {}

    async def upsert_candles(
        self, user_id: str, symbol: str, timeframe: str, bars: list[Bar]
    ) -> int:
        sym = symbol.upper()
        tf = timeframe.upper()
        for bar in bars:
            self.bars[(user_id, sym, tf, bar.time)] = bar
        return len(bars)

    async def list_candles(
        self,
        user_id: str,
        symbol: str,
        timeframe: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50000,
    ) -> list[Bar]:
        sym = symbol.upper()
        tf = timeframe.upper()
        items = [
            b for (uid, s, t, _), b in self.bars.items() if uid == user_id and s == sym and t == tf
        ]
        if start is not None:
            items = [b for b in items if b.time >= start]
        if end is not None:
            items = [b for b in items if b.time <= end]
        items.sort(key=lambda b: b.time)
        return items[:limit]

    async def list_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        grouped: dict[tuple[str, str], list[datetime]] = {}
        for uid, sym, tf, ts in self.bars:
            if uid == user_id:
                grouped.setdefault((sym, tf), []).append(ts)
        rows = []
        for (sym, tf), times in sorted(grouped.items()):
            rows.append((sym, tf, len(times), min(times), max(times)))
        return rows


class InMemoryBacktestTradeRepository:
    def __init__(self) -> None:
        self.trades: dict[tuple[str, str], list[SimulatedTrade]] = {}

    async def replace_run_trades(
        self, user_id: str, run_id: str, trades: list[SimulatedTrade]
    ) -> None:
        self.trades[(user_id, run_id)] = list(trades)

    async def list_run_trades(self, user_id: str, run_id: str) -> list[SimulatedTrade]:
        return list(self.trades.get((user_id, run_id), []))

    async def list_run_trades_page(
        self, user_id: str, run_id: str, *, page: int, page_size: int
    ) -> tuple[list[SimulatedTrade], int]:
        ordered = sorted(self.trades.get((user_id, run_id), []), key=lambda t: t.trade_number)
        start = (page - 1) * page_size
        return ordered[start : start + page_size], len(ordered)

    async def get_trade(
        self, user_id: str, run_id: str, trade_number: int
    ) -> SimulatedTrade | None:
        for t in self.trades.get((user_id, run_id), []):
            if t.trade_number == trade_number:
                return t
        return None


class InMemoryBacktestBenchmarkRepository:
    def __init__(self) -> None:
        self.bundles: dict[tuple[str, str], RunAnalysisBundle] = {}

    async def save_benchmarks(self, user_id: str, run_id: str, bundle: RunAnalysisBundle) -> None:
        self.bundles[(user_id, run_id)] = bundle

    async def get_benchmarks(self, user_id: str, run_id: str) -> RunAnalysisBundle | None:
        return self.bundles.get((user_id, run_id))


class InMemoryBacktestBatchRepository:
    def __init__(self) -> None:
        self.batches: dict[str, BacktestBatch] = {}

    async def create_batch(self, batch: BacktestBatch) -> None:
        self.batches[batch.id] = batch

    async def get_batch(self, user_id: str, batch_id: str) -> BacktestBatch | None:
        batch = self.batches.get(batch_id)
        return batch if batch is not None and batch.user_id == user_id else None

    async def list_batches(
        self,
        user_id: str,
        *,
        strategy_id: str | None = None,
        favorites_only: bool = False,
    ) -> list[BacktestBatch]:
        mine = [
            b
            for b in self.batches.values()
            if b.user_id == user_id
            and (strategy_id is None or b.strategy_id == strategy_id)
            and (not favorites_only or b.is_favorite)
        ]
        mine.sort(key=lambda b: (b.created_at, b.id), reverse=True)
        return mine

    async def update_batch(self, batch: BacktestBatch) -> None:
        existing = self.batches.get(batch.id)
        if existing is not None and existing.user_id == batch.user_id:
            self.batches[batch.id] = batch

    async def set_favorite(
        self, user_id: str, batch_id: str, is_favorite: bool
    ) -> BacktestBatch | None:
        batch = await self.get_batch(user_id, batch_id)
        if batch is None:
            return None
        updated = replace(batch, is_favorite=is_favorite, updated_at=datetime.now(UTC))
        self.batches[batch.id] = updated
        return updated
