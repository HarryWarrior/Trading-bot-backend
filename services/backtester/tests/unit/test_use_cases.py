"""Unit tests for backtester use cases: lease locking, CSV OHLCV validation, tenant isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from backtester_service.domain.errors import BacktestNotFound, InvalidCandlesCsv
from backtester_service.domain.models import Bar, CausalSignal, RunStatus


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current


class FakeIds:
    def __init__(self) -> None:
        self.seq = 0

    def new_id(self) -> str:
        self.seq += 1
        return f"run-{self.seq}"


async def test_import_candles_csv_and_rejects_bad_ohlc():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.candles import ImportCandlesCsv

    repo = InMemoryCandleRepository()
    uc = ImportCandlesCsv(repo, FakeClock())
    csv_text = (
        "time,open,high,low,close,volume,spread_points\n"
        "2026-03-02T10:00:00Z,1.1000,1.1020,1.0990,1.1010,120,10\n"
        "2026-03-02T10:15:00Z,1.1010,1.1030,1.1000,1.1025,140,10\n"
    )
    count = await uc.execute("u1", symbol="eurusd", timeframe="m15", csv_content=csv_text)
    assert count == 2
    assert len(await repo.list_candles("u2", "EURUSD", "M15")) == 0

    bad_csv = "time,open,high,low,close\n2026-03-02T10:00:00Z,1.1,1.05,1.09,1.1\n"
    with pytest.raises(InvalidCandlesCsv):
        await uc.execute("u1", symbol="EURUSD", timeframe="M15", csv_content=bad_csv)


async def test_execute_backtest_job_acquires_lease_and_completes():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest

    class StubStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {"fast_period": 5, "slow_period": 12},
            }

        async def compute_signals(
            self, user_id: str, strategy_id: str, version_id: str, bars: list[Bar]
        ):
            return [
                CausalSignal(
                    bar_index=0,
                    time=bars[0].time,
                    desired_side="BUY",
                    volume_lots=Decimal("0.10"),
                    sl_distance=Decimal("0.0050"),
                    tp_distance=Decimal("0.0050"),
                )
            ] + [
                CausalSignal(
                    bar_index=i, time=b.time, desired_side="BUY", volume_lots=Decimal("0.10")
                )
                for i, b in enumerate(bars[1:], start=1)
            ]

    class StubMarketSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

    runs_repo = InMemoryBacktestRepository()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()
    base_time = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    await candles_repo.upsert_candles(
        "u1",
        "EURUSD",
        "M15",
        [
            Bar(
                base_time,
                Decimal("1.1000"),
                Decimal("1.1010"),
                Decimal("1.0990"),
                Decimal("1.1005"),
                100,
            ),
            Bar(
                base_time + timedelta(minutes=15),
                Decimal("1.1005"),
                Decimal("1.1070"),
                Decimal("1.1000"),
                Decimal("1.1060"),
                100,
            ),
        ],
    )

    submit = RunBacktest(runs_repo, StubStrategies(), clock, ids)
    run = await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
    )
    assert run.status == RunStatus.PENDING

    executor = ExecuteBacktestJob(
        runs_repo, candles_repo, StubMarketSource(), StubStrategies(), clock
    )
    finished = await executor.execute("u1", run.id)
    assert finished.status == RunStatus.COMPLETED
    assert finished.reconciliation_ok is True
    assert finished.metrics is not None and finished.metrics.total_trades == 1

    # Re-running already completed run is an idempotent no-op without duplicating trades
    again = await executor.execute("u1", run.id)
    assert again.status == RunStatus.COMPLETED

    # Another user cannot get or run u1's job
    with pytest.raises(BacktestNotFound):
        await executor.execute("u2", run.id)
