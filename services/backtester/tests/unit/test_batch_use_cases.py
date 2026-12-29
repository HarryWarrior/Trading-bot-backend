"""Unit tests for Spec 020 multi-market batch orchestration use cases."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from backtester_service.adapters.outbound.memory_repositories import (
    InMemoryBacktestBatchRepository,
    InMemoryBacktestBenchmarkRepository,
    InMemoryBacktestRepository,
    InMemoryBacktestTradeRepository,
    InMemoryCandleRepository,
)
from backtester_service.application.use_cases.batches import (
    CreateBacktestBatch,
    ExecuteBacktestBatch,
    GetBacktestBatch,
    ListBacktestBatches,
    SetBatchFavorite,
)
from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest
from backtester_service.domain.errors import BacktestBatchNotFound, InvalidBacktestRequest
from backtester_service.domain.models import (
    AssetClass,
    Bar,
    BatchStatus,
    CausalSignal,
    RunStatus,
    SymbolSpecOverride,
)


class _StubClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        self._now = self._now + timedelta(seconds=1)
        return self._now


class _SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self) -> str:
        self._n += 1
        return f"id-{self._n}"


class _StubStrategies:
    async def resolve_version(
        self, user_id: str, strategy_id: str, version_id: str | None
    ) -> dict[str, Any]:
        return {
            "id": version_id or "ver-1",
            "strategy_id": strategy_id,
            "strategy_name": "EMA Trend M15",
            "template_key": "ema_atr_trend",
            "kind": "template",
            "params": {"fast_ema": 5, "slow_ema": 12, "atr_period": 5},
        }

    async def compute_signals(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        bars: list[Bar],
        params_override: dict[str, Any] | None = None,
    ) -> list[CausalSignal]:
        return [
            CausalSignal(
                bar_index=i,
                time=b.time,
                desired_side="BUY" if i % 12 == 1 else None,
                volume_lots=Decimal("0.10"),
                sl_distance=Decimal("0.0050"),
                tp_distance=Decimal("0.0050"),
            )
            for i, b in enumerate(bars)
        ]


class _EmptyMarketData:
    async def load_candles(
        self,
        user_id: str,
        symbol: str,
        timeframe: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        return []

    async def list_stored_symbols(self, user_id: str) -> list[dict[str, Any]]:
        return []

    async def request_candles(
        self,
        user_id: str,
        symbol: str,
        timeframe: str,
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        account_ref: str | None = None,
    ) -> dict[str, Any]:
        raise RuntimeError("MT5 offline")

    async def get_sync_status(self, user_id: str, command_id: str) -> dict[str, Any]:
        return {"command_id": command_id, "status": "failed", "message": "offline"}


def _make_bars(count: int = 80, start_price: Decimal = Decimal("1.1000")) -> list[Bar]:
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    bars: list[Bar] = []
    price = start_price
    for i in range(count):
        # Smooth oscillating trend so EMA crosses trigger trades
        delta = Decimal("0.0012") if (i // 10) % 2 == 0 else Decimal("-0.0008")
        o = price
        c = max(Decimal("0.5000"), price + delta)
        h = max(o, c) + Decimal("0.0005")
        lo = min(o, c) - Decimal("0.0005")
        bars.append(
            Bar(time=t0 + timedelta(minutes=15 * i), open=o, high=h, low=lo, close=c, volume=100)
        )
        price = c
    return bars


@pytest.mark.asyncio
async def test_create_and_execute_batch_handles_partial_failure_and_spec_overrides() -> None:
    runs_repo = InMemoryBacktestRepository()
    batches_repo = InMemoryBacktestBatchRepository()
    candles_repo = InMemoryCandleRepository()
    trades_repo = InMemoryBacktestTradeRepository()
    benchmarks_repo = InMemoryBacktestBenchmarkRepository()
    clock = _StubClock()
    ids = _SeqIds()
    strategies = _StubStrategies()

    # Seed candles ONLY for EURUSD and XAUUSD; NAS100 has no candles -> should fail gracefully
    await candles_repo.upsert_candles("u1", "EURUSD", "M15", _make_bars(90, Decimal("1.1000")))
    await candles_repo.upsert_candles("u1", "XAUUSD", "M15", _make_bars(90, Decimal("2000.00")))

    run_uc = RunBacktest(runs_repo, strategies, clock, ids)
    exec_job = ExecuteBacktestJob(
        runs_repo,
        candles_repo,
        _EmptyMarketData(),
        strategies,
        clock,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
        sync_poll_interval=0.01,
        sync_timeout_seconds=0.05,
    )
    create_batch = CreateBacktestBatch(batches_repo, run_uc, strategies, clock, ids)
    exec_batch = ExecuteBacktestBatch(batches_repo, runs_repo, exec_job, clock, max_concurrency=2)

    batch = await create_batch.execute(
        user_id="u1",
        strategy_id="strat-1",
        version_id="ver-1",
        symbols=["eurusd", "XAUUSD", "EURUSD", "NAS100"],  # duplicate should be deduplicated
        timeframe="M15",
        initial_balance=Decimal("10000"),
        per_symbol_specs={
            "EURUSD": SymbolSpecOverride(
                contract_size=Decimal("100000"), pip_size=Decimal("0.0001")
            )
        },
    )

    assert batch.symbols == ["EURUSD", "XAUUSD", "NAS100"]
    assert batch.status == BatchStatus.PENDING
    assert batch.spec_sources == {
        "EURUSD": "override",
        "XAUUSD": "default",
        "NAS100": "default",
    }
    # Child runs were persisted with batch_id
    eur_run = await runs_repo.get_run("u1", batch.run_ids["EURUSD"])
    assert eur_run is not None and eur_run.batch_id == batch.id
    assert eur_run.symbol_spec is not None and eur_run.symbol_spec.contract_size == Decimal(
        "100000"
    )

    finished = await exec_batch.execute("u1", batch.id)
    assert finished is not None
    assert finished.status == BatchStatus.PARTIAL_FAILED
    assert finished.aggregate is not None
    assert finished.aggregate.total_symbols == 3
    assert finished.aggregate.completed_symbols == 2
    assert finished.aggregate.failed_symbols == 1

    by_sym = {it.symbol: it for it in finished.items}
    assert by_sym["EURUSD"].status == RunStatus.COMPLETED
    assert by_sym["EURUSD"].asset_class == AssetClass.FOREX
    assert by_sym["EURUSD"].spec_source == "override"
    assert by_sym["XAUUSD"].status == RunStatus.COMPLETED
    assert by_sym["XAUUSD"].asset_class == AssetClass.METALS
    assert by_sym["NAS100"].status == RunStatus.FAILED
    assert by_sym["NAS100"].asset_class == AssetClass.INDICES
    assert by_sym["NAS100"].error_message

    # Tenant isolation & favorites
    get_uc = GetBacktestBatch(batches_repo)
    list_uc = ListBacktestBatches(batches_repo)
    fav_uc = SetBatchFavorite(batches_repo)

    with pytest.raises(BacktestBatchNotFound):
        await get_uc.execute("u2", batch.id)

    fav = await fav_uc.execute("u1", batch.id, True)
    assert fav.is_favorite is True
    assert len(await list_uc.execute("u1", favorites_only=True)) == 1
    assert len(await list_uc.execute("u1", strategy_id="other")) == 0


@pytest.mark.asyncio
async def test_create_batch_rejects_empty_or_too_many_symbols() -> None:
    runs_repo = InMemoryBacktestRepository()
    batches_repo = InMemoryBacktestBatchRepository()
    clock = _StubClock()
    ids = _SeqIds()
    strategies = _StubStrategies()
    run_uc = RunBacktest(runs_repo, strategies, clock, ids)
    create_batch = CreateBacktestBatch(batches_repo, run_uc, strategies, clock, ids)

    with pytest.raises(InvalidBacktestRequest):
        await create_batch.execute(
            user_id="u1",
            strategy_id="strat-1",
            version_id="ver-1",
            symbols=[],
            timeframe="M15",
            initial_balance=Decimal("10000"),
        )

    with pytest.raises(InvalidBacktestRequest):
        await create_batch.execute(
            user_id="u1",
            strategy_id="strat-1",
            version_id="ver-1",
            symbols=[f"SYM{i}" for i in range(21)],
            timeframe="M15",
            initial_balance=Decimal("10000"),
        )
