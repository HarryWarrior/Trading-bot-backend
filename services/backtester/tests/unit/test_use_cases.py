"""Unit tests for backtester use cases: lease locking, CSV OHLCV validation, tenant isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from backtester_service.domain.errors import (
    BacktestNotFound,
    InvalidCandlesCsv,
    UpstreamUnavailable,
)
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
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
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

        async def list_available_symbols(self, user_id: str):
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


async def test_execute_backtest_job_refreshes_cached_candles_from_bridge():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest

    observed_bar_counts: list[int] = []

    class StubStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {"fast_period": 5, "slow_period": 12},
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
        ):
            observed_bar_counts.append(len(bars))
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

    base_time = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    cached_bars = [
        Bar(
            base_time + timedelta(minutes=15 * i),
            Decimal("1.1000"),
            Decimal("1.1020"),
            Decimal("1.0990"),
            Decimal("1.1010"),
            100 + i,
        )
        for i in range(4)
    ]
    bridge_bars = [
        Bar(
            base_time + timedelta(minutes=15 * i),
            Decimal("1.1010"),
            Decimal("1.1070") if i == 5 else Decimal("1.1030"),
            Decimal("1.1000"),
            Decimal("1.1065") if i == 5 else Decimal("1.1020"),
            150 + i,
        )
        for i in range(3, 6)
    ]

    class RecordingMarketSource:
        def __init__(self) -> None:
            self.calls = 0

        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            self.calls += 1
            return list(bridge_bars)

        async def list_available_symbols(self, user_id: str):
            return []

    runs_repo = InMemoryBacktestRepository()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()
    await candles_repo.upsert_candles("u1", "EURUSD", "M15", cached_bars)

    submit = RunBacktest(runs_repo, StubStrategies(), clock, ids)
    run = await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
    )

    market_source = RecordingMarketSource()
    executor = ExecuteBacktestJob(runs_repo, candles_repo, market_source, StubStrategies(), clock)
    finished = await executor.execute("u1", run.id)

    assert market_source.calls == 1
    assert observed_bar_counts == [6]
    assert finished.status == RunStatus.COMPLETED
    assert finished.reconciliation_ok is True
    assert len(await candles_repo.list_candles("u1", "EURUSD", "M15")) == 6


@pytest.mark.parametrize("bridge_error", [UpstreamUnavailable("mt5-bridge timeout"), None])
async def test_execute_backtest_job_succeeds_with_cached_candles_when_bridge_empty_or_fails(
    bridge_error: Exception | None,
):
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest

    observed_bar_counts: list[int] = []

    class StubStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {"fast_period": 5, "slow_period": 12},
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
        ):
            observed_bar_counts.append(len(bars))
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

    class FailingOrEmptyMarketSource:
        def __init__(self) -> None:
            self.calls = 0

        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            self.calls += 1
            if bridge_error is not None:
                raise bridge_error
            return []

        async def list_available_symbols(self, user_id: str):
            return []

    base_time = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    csv_bars = [
        Bar(
            base_time + timedelta(minutes=15 * i),
            Decimal("1.1000"),
            Decimal("1.1070") if i == 2 else Decimal("1.1020"),
            Decimal("1.0990"),
            Decimal("1.1060") if i == 2 else Decimal("1.1010"),
            100 + i,
        )
        for i in range(3)
    ]

    runs_repo = InMemoryBacktestRepository()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()
    await candles_repo.upsert_candles("u1", "EURUSD", "M15", csv_bars)

    submit = RunBacktest(runs_repo, StubStrategies(), clock, ids)
    run = await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
    )

    market_source = FailingOrEmptyMarketSource()
    executor = ExecuteBacktestJob(runs_repo, candles_repo, market_source, StubStrategies(), clock)
    finished = await executor.execute("u1", run.id)

    assert market_source.calls == 1
    assert observed_bar_counts == [3]
    assert finished.status == RunStatus.COMPLETED
    assert finished.reconciliation_ok is True


async def test_list_candle_symbols_merges_local_and_bridge_summaries():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.candles import ListCandleSymbols

    t0 = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)
    t1 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 3, 2, 10, 15, tzinfo=UTC)
    t3 = datetime(2026, 3, 3, 12, 0, tzinfo=UTC)

    candles_repo = InMemoryCandleRepository()
    await candles_repo.upsert_candles(
        "u1",
        "EURUSD",
        "M15",
        [
            Bar(t1, Decimal("1.1000"), Decimal("1.1010"), Decimal("1.0990"), Decimal("1.1005"), 10),
            Bar(t2, Decimal("1.1005"), Decimal("1.1020"), Decimal("1.1000"), Decimal("1.1015"), 12),
        ],
    )
    await candles_repo.upsert_candles(
        "u1",
        "XAUUSD",
        "H1",
        [
            Bar(t0, Decimal("2000.0"), Decimal("2010.0"), Decimal("1995.0"), Decimal("2005.0"), 50),
        ],
    )

    class StubBridgeSymbolsSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

        async def list_available_symbols(self, user_id: str):
            assert user_id == "u1"
            return [
                ("EURUSD", "M15", 25, t0, t3),
                ("GBPUSD", "M15", 12, t1, t2),
            ]

    uc = ListCandleSymbols(candles_repo, StubBridgeSymbolsSource())
    rows = await uc.execute("u1")
    assert rows == [
        ("EURUSD", "M15", 25, t0, t3),
        ("GBPUSD", "M15", 12, t1, t2),
        ("XAUUSD", "H1", 1, t0, t0),
    ]


@pytest.mark.parametrize("bridge_error", [UpstreamUnavailable("bridge down"), None])
async def test_list_candle_symbols_falls_back_when_bridge_unavailable_or_empty(
    bridge_error: Exception | None,
):
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.candles import ListCandleSymbols

    t1 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 3, 2, 10, 15, tzinfo=UTC)
    candles_repo = InMemoryCandleRepository()
    await candles_repo.upsert_candles(
        "u1",
        "EURUSD",
        "M15",
        [
            Bar(t1, Decimal("1.1000"), Decimal("1.1010"), Decimal("1.0990"), Decimal("1.1005"), 10),
            Bar(t2, Decimal("1.1005"), Decimal("1.1020"), Decimal("1.1000"), Decimal("1.1015"), 12),
        ],
    )

    class FailingBridgeSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

        async def list_available_symbols(self, user_id: str):
            if bridge_error is not None:
                raise bridge_error
            return []

    uc = ListCandleSymbols(candles_repo, FailingBridgeSource())
    rows = await uc.execute("u1")
    assert rows == [("EURUSD", "M15", 2, t1, t2)]


async def test_bridge_candles_source_lists_symbols_and_uses_50000_limit():
    import httpx

    from backtester_service.adapters.outbound.http_gateways import BridgeCandlesSource

    seen_requests: list[tuple[str, dict[str, str], str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (request.url.path, dict(request.url.params), request.headers.get("X-Service-Key"))
        )
        if request.url.path.endswith("/symbols"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "items": [
                            {
                                "symbol": "EURUSD",
                                "timeframe": "M15",
                                "count": 42,
                                "first_time": "2026-03-01T08:00:00Z",
                                "last_time": "2026-03-02T10:15:00Z",
                            }
                        ]
                    }
                },
            )
        return httpx.Response(200, json={"data": {"items": []}})

    source = BridgeCandlesSource(
        "http://bridge.local",
        "svc-key",
        transport=httpx.MockTransport(handler),
    )
    assert await source.load_candles("u1", symbol="eurusd", timeframe="m15") == []
    assert seen_requests[-1] == (
        "/api/v1/mt5-bridge/internal/market/candles",
        {"user_id": "u1", "symbol": "EURUSD", "timeframe": "M15", "limit": "50000"},
        "svc-key",
    )

    symbols = await source.list_available_symbols("u1")
    assert symbols == [
        (
            "EURUSD",
            "M15",
            42,
            datetime(2026, 3, 1, 8, 0, tzinfo=UTC),
            datetime(2026, 3, 2, 10, 15, tzinfo=UTC),
        )
    ]
    assert seen_requests[-1] == (
        "/api/v1/mt5-bridge/internal/market/symbols",
        {"user_id": "u1"},
        "svc-key",
    )

    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "down"}})

    failing_source = BridgeCandlesSource(
        "http://bridge.local",
        "svc-key",
        transport=httpx.MockTransport(failing_handler),
    )
    assert await failing_source.list_available_symbols("u1") == []

    def error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    error_source = BridgeCandlesSource(
        "http://bridge.local",
        "svc-key",
        transport=httpx.MockTransport(error_handler),
    )
    assert await error_source.list_available_symbols("u1") == []


async def test_bridge_candles_source_request_sync_and_status():
    import json

    import httpx

    from backtester_service.adapters.outbound.http_gateways import BridgeCandlesSource
    from backtester_service.domain.errors import InvalidBacktestRequest, SyncCommandNotFound

    seen_calls: list[tuple[str, str, dict[str, str], dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_calls.append((request.method, request.url.path, dict(request.url.params), body))
        if request.url.path == "/api/v1/mt5-bridge/internal/accounts":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "items": [
                            {
                                "account_ref": "111@Disconnected",
                                "status": "disconnected",
                                "last_heartbeat": "2026-03-01T10:00:00Z",
                            },
                            {
                                "account_ref": "222@XMGlobal-MT5 2",
                                "status": "connected",
                                "last_heartbeat": "2026-03-02T11:59:00Z",
                            },
                        ]
                    }
                },
            )
        if request.url.path == "/api/v1/mt5-bridge/commands":
            return httpx.Response(
                201,
                json={
                    "data": {
                        "command": {
                            "id": "cmd-uuid-1",
                            "account_ref": body["account_ref"],
                            "status": "PENDING",
                            "symbol": body["symbol"],
                            "timeframe": body["timeframe"],
                        }
                    }
                },
            )
        if request.url.path == "/api/v1/mt5-bridge/internal/commands/cmd-uuid-1":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "command": {
                            "id": "cmd-uuid-1",
                            "account_ref": "222@XMGlobal-MT5 2",
                            "status": "ACKED_DONE",
                            "message": "Uploaded 300 candles",
                        }
                    }
                },
            )
        return httpx.Response(404, json={"error": {"message": "Not found"}})

    source = BridgeCandlesSource(
        "http://bridge.local",
        "svc-key",
        transport=httpx.MockTransport(handler),
    )
    start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    end = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)
    sync_res = await source.request_candle_sync(
        "u1", symbol="eurusd", timeframe="m15", start=start, end=end
    )
    assert sync_res == {
        "command_id": "cmd-uuid-1",
        "account_ref": "222@XMGlobal-MT5 2",
        "status": "PENDING",
        "symbol": "EURUSD",
        "timeframe": "M15",
    }
    assert seen_calls[1][0] == "POST"
    assert seen_calls[1][1] == "/api/v1/mt5-bridge/commands"
    assert seen_calls[1][3]["action"] == "FETCH_CANDLES"
    assert seen_calls[1][3]["ttl_seconds"] == 300
    assert seen_calls[1][3]["account_ref"] == "222@XMGlobal-MT5 2"

    status_res = await source.get_candle_sync_status("u1", "cmd-uuid-1")
    assert status_res == {
        "command_id": "cmd-uuid-1",
        "status": "ACKED_DONE",
        "message": "Uploaded 300 candles",
        "account_ref": "222@XMGlobal-MT5 2",
    }

    with pytest.raises(SyncCommandNotFound):
        await source.get_candle_sync_status("u1", "unknown-cmd")

    # Selecting a disconnected or missing account raises InvalidBacktestRequest
    with pytest.raises(InvalidBacktestRequest):
        await source.request_candle_sync(
            "u1",
            symbol="EURUSD",
            timeframe="M15",
            start=start,
            end=end,
            account_ref="111@Disconnected",
        )

    def no_connected_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"items": []}})

    no_acct_source = BridgeCandlesSource(
        "http://bridge.local",
        "svc-key",
        transport=httpx.MockTransport(no_connected_handler),
    )
    with pytest.raises(InvalidBacktestRequest):
        await no_acct_source.request_candle_sync(
            "u1", symbol="EURUSD", timeframe="M15", start=start, end=end
        )


async def test_sync_candles_from_bridge_use_case_validation():
    from backtester_service.application.use_cases.candles import (
        GetCandleSyncStatus,
        SyncCandlesFromBridge,
    )
    from backtester_service.domain.errors import InvalidBacktestRequest

    class StubSyncSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

        async def list_available_symbols(self, user_id: str):
            return []

        async def request_candle_sync(
            self,
            user_id: str,
            *,
            symbol: str,
            timeframe: str,
            start: datetime,
            end: datetime,
            account_ref: str | None = None,
        ):
            return {
                "command_id": "cmd-1",
                "account_ref": account_ref or "100@Demo",
                "status": "PENDING",
                "symbol": symbol,
                "timeframe": timeframe,
            }

        async def get_candle_sync_status(self, user_id: str, command_id: str):
            return {
                "command_id": command_id,
                "status": "ACKED_DONE",
                "message": "Uploaded 100 candles",
                "account_ref": "100@Demo",
            }

    src = StubSyncSource()
    sync_uc = SyncCandlesFromBridge(src)
    status_uc = GetCandleSyncStatus(src)
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 2, 1, 0, 0, tzinfo=UTC)

    out = await sync_uc.execute("u1", symbol="eurusd", timeframe="h1", start_date=t0, end_date=t1)
    assert out["symbol"] == "EURUSD"
    assert out["timeframe"] == "H1"
    assert (await status_uc.execute("u1", "cmd-1"))["status"] == "ACKED_DONE"

    with pytest.raises(InvalidBacktestRequest):
        await sync_uc.execute("u1", symbol="EURUSD", timeframe="H1", start_date=t1, end_date=t0)


async def test_execute_backtest_job_auto_syncs_missing_history_when_start_date_set():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest

    start_date = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    end_date = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)

    class StubStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {"fast_period": 5, "slow_period": 12},
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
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

    class AutoSyncMarketSource:
        def __init__(self) -> None:
            self.synced = False
            self.polls = 0
            self.load_calls = 0

        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            self.load_calls += 1
            if not self.synced:
                # Only recent bar far after start_date
                return [
                    Bar(
                        datetime(2026, 3, 2, 10, 0, tzinfo=UTC),
                        Decimal("1.1000"),
                        Decimal("1.1010"),
                        Decimal("1.0990"),
                        Decimal("1.1005"),
                        100,
                    )
                ]
            return [
                Bar(
                    start_date,
                    Decimal("1.0900"),
                    Decimal("1.0920"),
                    Decimal("1.0890"),
                    Decimal("1.0910"),
                    100,
                ),
                Bar(
                    start_date + timedelta(minutes=15),
                    Decimal("1.0910"),
                    Decimal("1.0980"),
                    Decimal("1.0905"),
                    Decimal("1.0970"),
                    120,
                ),
            ]

        async def list_available_symbols(self, user_id: str):
            return []

        async def request_candle_sync(
            self,
            user_id: str,
            *,
            symbol: str,
            timeframe: str,
            start: datetime,
            end: datetime,
            account_ref=None,
        ):
            return {
                "command_id": "cmd-auto-1",
                "account_ref": "100@Demo",
                "status": "PENDING",
                "symbol": symbol,
                "timeframe": timeframe,
            }

        async def get_candle_sync_status(self, user_id: str, command_id: str):
            self.polls += 1
            if self.polls >= 2:
                self.synced = True
                return {
                    "command_id": command_id,
                    "status": "ACKED_DONE",
                    "message": "Uploaded 2 candles",
                    "account_ref": "100@Demo",
                }
            return {
                "command_id": command_id,
                "status": "LEASED",
                "message": "",
                "account_ref": "100@Demo",
            }

    class ProgressRecordingRepo(InMemoryBacktestRepository):
        def __init__(self) -> None:
            super().__init__()
            self.progress_history: list[int] = []

        async def update_progress(
            self, user_id: str, run_id: str, owner: str, progress_pct: int, now: datetime
        ) -> None:
            self.progress_history.append(progress_pct)
            await super().update_progress(user_id, run_id, owner, progress_pct, now)

    runs_repo = ProgressRecordingRepo()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()
    submit = RunBacktest(runs_repo, StubStrategies(), clock, ids)
    run = await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        start_date=start_date,
        end_date=end_date,
    )

    src = AutoSyncMarketSource()
    executor = ExecuteBacktestJob(
        runs_repo,
        candles_repo,
        src,
        StubStrategies(),
        clock,
        sync_poll_interval=0.01,
        sync_timeout_seconds=1.0,
    )
    finished = await executor.execute("u1", run.id)

    assert src.load_calls == 2
    assert src.polls == 2
    assert 15 in runs_repo.progress_history
    assert 30 in runs_repo.progress_history
    assert finished.status == RunStatus.COMPLETED
    assert finished.reconciliation_ok is True
    cached = await candles_repo.list_candles("u1", "EURUSD", "M15")
    assert cached[0].time == start_date


async def test_execute_backtest_job_graceful_fallback_when_no_ea_connected():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import ExecuteBacktestJob, RunBacktest
    from backtester_service.domain.errors import InvalidBacktestRequest

    start_date = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    csv_start = start_date + timedelta(days=10)

    class StubStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {"fast_period": 5, "slow_period": 12},
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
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

    class NoEaMarketSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

        async def list_available_symbols(self, user_id: str):
            return []

        async def request_candle_sync(
            self,
            user_id: str,
            *,
            symbol: str,
            timeframe: str,
            start: datetime,
            end: datetime,
            account_ref=None,
        ):
            raise InvalidBacktestRequest("No connected MT5 account found")

        async def get_candle_sync_status(self, user_id: str, command_id: str):
            raise AssertionError("Should not poll when request_candle_sync failed")

    runs_repo = InMemoryBacktestRepository()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()
    await candles_repo.upsert_candles(
        "u1",
        "EURUSD",
        "M15",
        [
            Bar(
                csv_start,
                Decimal("1.1000"),
                Decimal("1.1010"),
                Decimal("1.0990"),
                Decimal("1.1005"),
                100,
            ),
            Bar(
                csv_start + timedelta(minutes=15),
                Decimal("1.1005"),
                Decimal("1.1070"),
                Decimal("1.1000"),
                Decimal("1.1060"),
                120,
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
        start_date=start_date,
        end_date=csv_start + timedelta(hours=1),
    )

    executor = ExecuteBacktestJob(
        runs_repo,
        candles_repo,
        NoEaMarketSource(),
        StubStrategies(),
        clock,
        sync_poll_interval=0.01,
        sync_timeout_seconds=1.0,
    )
    finished = await executor.execute("u1", run.id)
    assert finished.status == RunStatus.COMPLETED
    assert finished.reconciliation_ok is True


async def test_spec010_use_cases_benchmarks_cost_sensitivity_and_trade_context():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestBenchmarkRepository,
        InMemoryBacktestRepository,
        InMemoryBacktestTradeRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import (
        ExecuteBacktestJob,
        GetRunBenchmarks,
        GetRunCostSensitivity,
        GetTradeContext,
        ListRunTrades,
        RunBacktest,
    )
    from backtester_service.domain.errors import BacktestTradeNotFound
    from backtester_service.domain.models import (
        BenchmarkConfig,
        ExecutionGuards,
        RiskConfig,
        ValidationConfig,
    )

    class StubStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {},
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
        ):
            return [
                CausalSignal(
                    bar_index=i,
                    time=b.time,
                    desired_side="BUY" if i % 15 == 0 else None,
                    volume_lots=Decimal("0.10"),
                    sl_distance=Decimal("0.0020"),
                    tp_distance=Decimal("0.0040"),
                )
                for i, b in enumerate(bars)
            ]

    class EmptyMarketSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

        async def list_available_symbols(self, user_id: str):
            return []

    runs_repo = InMemoryBacktestRepository()
    trades_repo = InMemoryBacktestTradeRepository()
    benchmarks_repo = InMemoryBacktestBenchmarkRepository()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()

    t0 = datetime(2026, 2, 2, 0, 0, tzinfo=UTC)
    bars = [
        Bar(
            time=t0 + timedelta(hours=i),
            open=Decimal("1.1000") + Decimal("0.0001") * i,
            high=Decimal("1.1006") + Decimal("0.0001") * i,
            low=Decimal("1.0995") + Decimal("0.0001") * i,
            close=Decimal("1.1002") + Decimal("0.0001") * i,
            volume=100,
            spread_points=10,
        )
        for i in range(80)
    ]
    await candles_repo.upsert_candles("u1", "EURUSD", "H1", bars)

    submit = RunBacktest(runs_repo, StubStrategies(), clock, ids)
    run = await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        risk_config=RiskConfig(
            sl_mode="pips",
            sl_pips=Decimal("20"),
            tp_mode="rr_multiple",
            target_rr=Decimal("2.0"),
            sizing_mode="fixed_lots",
            fixed_lots=Decimal("0.10"),
        ),
        execution_guards=ExecutionGuards(max_spread_to_sl_ratio=Decimal("0.20")),
        validation_config=ValidationConfig(
            validation_mode="is_oos_split",
            oos_ratio=Decimal("0.30"),
            embargo_bars=4,
            benchmark_config=BenchmarkConfig(random_trials=50, random_seed_base=1000),
        ),
    )
    assert len(run.warnings) == 1
    assert "0.15" in run.warnings[0]

    executor = ExecuteBacktestJob(
        runs_repo,
        candles_repo,
        EmptyMarketSource(),
        StubStrategies(),
        clock,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
    )
    finished = await executor.execute("u1", run.id)
    assert finished.status == RunStatus.COMPLETED
    assert finished.data_integrity_passed is True
    assert finished.representative_picks is not None
    assert finished.is_metrics is not None
    assert finished.oos_metrics is not None

    listed_trades = await ListRunTrades(runs_repo, trades_repo).execute("u1", run.id)
    assert len(listed_trades) >= 1

    bench_bundle = await GetRunBenchmarks(runs_repo, benchmarks_repo).execute("u1", run.id)
    assert bench_bundle.benchmark_suite is not None
    assert bench_bundle.period_stability is not None
    assert bench_bundle.period_stability.embargo_bars == 4

    cost_bundle = await GetRunCostSensitivity(runs_repo, benchmarks_repo).execute("u1", run.id)
    assert cost_bundle.cost_sensitivity is not None
    assert len(cost_bundle.cost_sensitivity.points) == 5

    ctx = await GetTradeContext(runs_repo, trades_repo, candles_repo).execute(
        "u1", run.id, listed_trades[0].trade_number, bars_before=20, bars_after=10
    )
    assert len(ctx.bars) <= 200
    assert ctx.bars[ctx.entry_bar_index].time == listed_trades[0].entry_time

    with pytest.raises(BacktestNotFound):
        await GetRunBenchmarks(runs_repo, benchmarks_repo).execute("u2", run.id)
    with pytest.raises(BacktestTradeNotFound):
        await GetTradeContext(runs_repo, trades_repo, candles_repo).execute("u1", run.id, 9999)


async def test_trade_pagination_favorites_and_params_override_use_cases():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestRepository,
        InMemoryBacktestTradeRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import (
        ExecuteBacktestJob,
        ListRuns,
        ListRunTrades,
        RunBacktest,
        SetRunFavorite,
    )
    from backtester_service.domain.errors import BacktestNotFound
    from backtester_service.domain.models import BacktestRun, RunStatus

    recorded_overrides: list[dict | None] = []

    class CapturingStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "template_key": "ema_atr_trend",
                "params": {"fast_period": 10, "slow_period": 30, "atr_period": 14},
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
        ):
            recorded_overrides.append(params_override)
            return [
                CausalSignal(
                    bar_index=i,
                    time=b.time,
                    desired_side="BUY" if i % 2 == 0 else None,
                    volume_lots=Decimal("0.10"),
                    sl_distance=Decimal("0.0020"),
                    tp_distance=Decimal("0.0040"),
                )
                for i, b in enumerate(bars)
            ]

    class EmptyMarketSource:
        async def load_candles(
            self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
        ):
            return []

        async def list_available_symbols(self, user_id: str):
            return []

    runs_repo = InMemoryBacktestRepository()
    trades_repo = InMemoryBacktestTradeRepository()
    candles_repo = InMemoryCandleRepository()
    clock = FakeClock()
    ids = FakeIds()

    t0 = datetime(2026, 2, 2, 0, 0, tzinfo=UTC)
    bars = [
        Bar(
            time=t0 + timedelta(hours=i),
            open=Decimal("1.1000") + Decimal("0.0001") * i,
            high=Decimal("1.1006") + Decimal("0.0001") * i,
            low=Decimal("1.0995") + Decimal("0.0001") * i,
            close=Decimal("1.1002") + Decimal("0.0001") * i,
            volume=100,
            spread_points=10,
        )
        for i in range(12)
    ]
    await candles_repo.upsert_candles("u1", "EURUSD", "H1", bars)

    submit = RunBacktest(runs_repo, CapturingStrategies(), clock, ids)
    run1 = await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        params_override={"fast_period": 5},
    )
    assert run1.params == {"fast_period": 5, "slow_period": 30, "atr_period": 14}
    assert run1.is_favorite is False

    await submit.execute(
        user_id="u1",
        strategy_id="s1",
        version_id=None,
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
    )

    executor = ExecuteBacktestJob(
        runs_repo,
        candles_repo,
        EmptyMarketSource(),
        CapturingStrategies(),
        clock,
        trades_repo=trades_repo,
    )
    finished = await executor.execute("u1", run1.id)
    assert finished.status == RunStatus.COMPLETED
    assert recorded_overrides == [{"fast_period": 5, "slow_period": 30, "atr_period": 14}]

    # Pagination over backtest_trades
    page1, total1 = await ListRunTrades(runs_repo, trades_repo).execute_page(
        "u1", run1.id, page=1, page_size=1
    )
    assert total1 >= 1
    assert len(page1) == 1
    assert page1[0].trade_number == 1

    # Legacy fallback when trades_repo is empty for a legacy run
    legacy_run = BacktestRun(
        id="legacy-run",
        user_id="u1",
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_atr_trend",
        params={},
        symbol="EURUSD",
        timeframe="H1",
        initial_balance=Decimal("5000.00"),
        spread_points=12,
        commission_per_lot=Decimal("7.00"),
        slippage_points=2,
        status=RunStatus.COMPLETED,
        progress_pct=100,
        created_at=clock.now(),
        updated_at=clock.now(),
        trades=list(finished.trades),
    )
    await runs_repo.create_run(legacy_run)
    leg_page, leg_total = await ListRunTrades(runs_repo, trades_repo).execute_page(
        "u1", "legacy-run", page=1, page_size=1
    )
    assert leg_total == len(finished.trades)
    assert len(leg_page) == 1

    # Favorites & cross-tenant 404
    fav = await SetRunFavorite(runs_repo).execute("u1", run1.id, True)
    assert fav.is_favorite is True
    all_runs = await ListRuns(runs_repo).execute("u1")
    fav_runs = await ListRuns(runs_repo).execute("u1", favorites_only=True)
    assert len(all_runs) == 3
    assert [r.id for r in fav_runs] == [run1.id]

    with pytest.raises(BacktestNotFound):
        await SetRunFavorite(runs_repo).execute("u2", run1.id, True)


async def test_custom_dsl_hydrates_risk_config_guards_and_returns_rigor_summary():
    from backtester_service.adapters.outbound.memory_repositories import (
        InMemoryBacktestBenchmarkRepository,
        InMemoryBacktestRepository,
        InMemoryBacktestTradeRepository,
        InMemoryCandleRepository,
    )
    from backtester_service.application.use_cases.runs import (
        ExecuteBacktestJob,
        GetRigorRunForVersion,
        RunBacktest,
    )
    from backtester_service.domain.models import ValidationConfig

    class StubCustomStrategies:
        async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
            return {
                "id": version_id or "v1",
                "strategy_id": strategy_id,
                "kind": "custom_dsl",
                "template_key": None,
                "definition_sha256": "abc123sha",
                "params": {},
                "risk_config": {
                    "sl_mode": "pips",
                    "sl_pips": 20.0,
                    "tp_mode": "rr_multiple",
                    "target_rr": 2.0,
                    "sizing_mode": "fixed_lots",
                    "fixed_lots": 0.10,
                },
                "execution_guards": {
                    "session_start_utc": 0,
                    "session_end_utc": 23,
                    "max_spread_to_sl_ratio": 0.15,
                },
            }

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
        ):
            return [
                CausalSignal(
                    bar_index=i,
                    time=b.time,
                    desired_side="BUY" if i == 2 else None,
                    volume_lots=Decimal("0.10"),
                    exit_long=(i == 10),
                )
                for i, b in enumerate(bars)
            ]

    class EmptyMarketSource:
        async def load_candles(self, user_id, *, symbol, timeframe, start=None, end=None):
            return []

        async def list_available_symbols(self, user_id):
            return []

    runs_repo = InMemoryBacktestRepository()
    candles_repo = InMemoryCandleRepository()
    trades_repo = InMemoryBacktestTradeRepository()
    bench_repo = InMemoryBacktestBenchmarkRepository()
    clock = FakeClock()
    ids = FakeIds()

    t0 = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    bars = [
        Bar(
            t0 + timedelta(minutes=15 * i),
            Decimal("1.1000"),
            Decimal("1.1010"),
            Decimal("1.0990"),
            Decimal("1.1005"),
            100,
        )
        for i in range(60)
    ]
    await candles_repo.upsert_candles("u1", "EURUSD", "M15", bars)

    submit = RunBacktest(runs_repo, StubCustomStrategies(), clock, ids)
    run = await submit.execute(
        user_id="u1",
        strategy_id="strat-dsl",
        version_id="ver-1",
        symbol="EURUSD",
        timeframe="M15",
        initial_balance=Decimal("5000.00"),
        validation_config=ValidationConfig(validation_mode="is_oos_split", embargo_bars=2),
    )
    assert run.strategy_kind == "custom_dsl"
    assert run.definition_sha256 == "abc123sha"
    assert run.template_key is None
    assert run.risk_config is not None and run.risk_config.sl_mode == "pips"
    assert run.execution_guards is not None and run.execution_guards.session_end_utc == 23

    rigor_uc = GetRigorRunForVersion(runs_repo, bench_repo)
    assert await rigor_uc.execute("u1", "strat-dsl", "ver-1") is None

    executor = ExecuteBacktestJob(
        runs_repo,
        candles_repo,
        EmptyMarketSource(),
        StubCustomStrategies(),
        clock,
        trades_repo=trades_repo,
        benchmarks_repo=bench_repo,
    )
    completed = await executor.execute("u1", run.id)
    assert completed.status == RunStatus.COMPLETED

    rigor = await rigor_uc.execute("u1", "strat-dsl", "ver-1")
    assert rigor is not None
    assert rigor["run_id"] == run.id
    assert rigor["definition_sha256"] == "abc123sha"
    assert rigor["data_integrity_passed"] is True
    assert rigor["validation_mode"] == "is_oos_split"
    assert rigor["has_benchmark_suite"] is True
    assert rigor["has_period_stability"] is True
    assert 1.5 in rigor["cost_sensitivity_multipliers"]
