from datetime import datetime
from typing import Protocol

from backtester_service.domain.models import (
    BacktestBatch,
    BacktestRun,
    Bar,
    RunAnalysisBundle,
    SimulatedTrade,
)


class BacktestRepository(Protocol):
    async def create_run(self, run: BacktestRun) -> None: ...

    async def get_run(self, user_id: str, run_id: str) -> BacktestRun | None: ...

    async def list_runs(
        self, user_id: str, *, favorites_only: bool = False
    ) -> list[BacktestRun]: ...

    async def set_favorite(
        self, user_id: str, run_id: str, is_favorite: bool
    ) -> BacktestRun | None: ...

    async def acquire_lease(
        self,
        user_id: str,
        run_id: str,
        owner: str,
        now: datetime,
        lease_seconds: int = 120,
    ) -> BacktestRun | None: ...

    async def update_progress(
        self, user_id: str, run_id: str, owner: str, progress_pct: int, now: datetime
    ) -> None: ...

    async def save_result(self, user_id: str, run: BacktestRun) -> None: ...

    async def mark_failed(
        self, user_id: str, run_id: str, error_message: str, now: datetime
    ) -> BacktestRun | None: ...


class CandleRepository(Protocol):
    async def upsert_candles(
        self, user_id: str, symbol: str, timeframe: str, bars: list[Bar]
    ) -> int: ...

    async def list_candles(
        self,
        user_id: str,
        symbol: str,
        timeframe: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50000,
    ) -> list[Bar]: ...

    async def list_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]: ...


class BacktestTradeRepository(Protocol):
    async def replace_run_trades(
        self, user_id: str, run_id: str, trades: list[SimulatedTrade]
    ) -> None: ...

    async def list_run_trades(self, user_id: str, run_id: str) -> list[SimulatedTrade]: ...

    async def list_run_trades_page(
        self, user_id: str, run_id: str, *, page: int, page_size: int
    ) -> tuple[list[SimulatedTrade], int]: ...

    async def get_trade(
        self, user_id: str, run_id: str, trade_number: int
    ) -> SimulatedTrade | None: ...


class BacktestBenchmarkRepository(Protocol):
    async def save_benchmarks(
        self, user_id: str, run_id: str, bundle: RunAnalysisBundle
    ) -> None: ...

    async def get_benchmarks(self, user_id: str, run_id: str) -> RunAnalysisBundle | None: ...


class BacktestBatchRepository(Protocol):
    async def create_batch(self, batch: BacktestBatch) -> None: ...

    async def get_batch(self, user_id: str, batch_id: str) -> BacktestBatch | None: ...

    async def list_batches(
        self,
        user_id: str,
        *,
        strategy_id: str | None = None,
        favorites_only: bool = False,
    ) -> list[BacktestBatch]: ...

    async def update_batch(self, batch: BacktestBatch) -> None: ...

    async def set_favorite(
        self, user_id: str, batch_id: str, is_favorite: bool
    ) -> BacktestBatch | None: ...
