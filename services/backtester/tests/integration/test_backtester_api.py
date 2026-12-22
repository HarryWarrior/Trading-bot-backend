"""Integration tests for backtester HTTP API and MongoDB persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import jwt
import pytest
import pytest_asyncio

from backtester_service.adapters.outbound.mongo_repositories import (
    MongoBacktestRepository,
    MongoCandleRepository,
)
from backtester_service.domain.models import Bar, CausalSignal
from backtester_service.main import create_app
from backtester_service.settings import BacktesterSettings
from trading_shared.mongo import create_mongo_client

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-service-key-with-enough-length-0123456789"
BASE = "/api/v1/backtester"


def auth(user_id: str = "alice") -> dict[str, str]:
    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "email": f"{user_id}@mail.com",
        "role": "user",
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


class StubStrategyGateway:
    async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
        return {
            "id": version_id or "ver-1",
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
    ) -> list[CausalSignal]:
        return [
            CausalSignal(
                bar_index=0,
                time=bars[0].time,
                desired_side="BUY",
                volume_lots=Decimal("0.10"),
                sl_distance=Decimal("0.0050"),
                tp_distance=Decimal("0.0040"),
            )
        ] + [
            CausalSignal(
                bar_index=i,
                time=b.time,
                desired_side="BUY",
                volume_lots=Decimal("0.10"),
            )
            for i, b in enumerate(bars[1:], start=1)
        ]


class StubBridgeMarketSource:
    def __init__(self) -> None:
        self.sync_commands: dict[str, dict[str, str]] = {}

    async def load_candles(
        self, user_id: str, *, symbol: str, timeframe: str, start=None, end=None
    ):
        t0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
        return [
            Bar(
                t0, Decimal("1.1000"), Decimal("1.1010"), Decimal("1.0990"), Decimal("1.1005"), 100
            ),
            Bar(
                t0 + timedelta(minutes=15),
                Decimal("1.1005"),
                Decimal("1.1080"),
                Decimal("1.1000"),
                Decimal("1.1070"),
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
        account_ref: str | None = None,
    ):
        from backtester_service.domain.errors import InvalidBacktestRequest

        if user_id == "no-ea-user":
            raise InvalidBacktestRequest("No connected MT5 account found")
        cmd_id = f"sync-{user_id}-1"
        ref = account_ref or "1001@Demo"
        self.sync_commands[cmd_id] = {
            "user_id": user_id,
            "command_id": cmd_id,
            "account_ref": ref,
            "status": "PENDING",
            "message": "",
            "symbol": symbol,
            "timeframe": timeframe,
        }
        return {
            "command_id": cmd_id,
            "account_ref": ref,
            "status": "PENDING",
            "symbol": symbol,
            "timeframe": timeframe,
        }

    async def get_candle_sync_status(self, user_id: str, command_id: str):
        from backtester_service.domain.errors import SyncCommandNotFound

        row = self.sync_commands.get(command_id)
        if row is None or row["user_id"] != user_id:
            raise SyncCommandNotFound(command_id)
        return {
            "command_id": row["command_id"],
            "status": row["status"],
            "message": row["message"],
            "account_ref": row["account_ref"],
        }


@pytest_asyncio.fixture
async def mongo_db():
    client = create_mongo_client(MONGO_URL)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db = client[f"test_backtester_{uuid.uuid4().hex}"]
    try:
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


def _make_settings() -> BacktesterSettings:
    return BacktesterSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
    )


async def test_mongo_repositories_and_api_end_to_end(mongo_db):
    runs_repo = MongoBacktestRepository(mongo_db)
    candles_repo = MongoCandleRepository(mongo_db)
    await runs_repo.create_indexes()
    await candles_repo.create_indexes()

    app = create_app(
        _make_settings(),
        runs=runs_repo,
        candles=candles_repo,
        strategies=StubStrategyGateway(),
        market_source=StubBridgeMarketSource(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Import CSV candles for Alice
        csv_body = (
            "time,open,high,low,close,volume,spread_points\n"
            "2026-03-02T10:00:00Z,1.1000,1.1010,1.0990,1.1005,100,10\n"
            "2026-03-02T10:15:00Z,1.1030,1.1095,1.1020,1.1090,150,10\n"
        )
        imp = await client.post(
            f"{BASE}/candles/import",
            json={"symbol": "EURUSD", "timeframe": "M15", "csv_content": csv_body},
            headers=auth("alice"),
        )
        assert imp.status_code == 201
        assert imp.json()["data"]["candles_imported"] == 2

        syms = await client.get(f"{BASE}/candles/symbols", headers=auth("alice"))
        assert syms.status_code == 200
        assert syms.json()["data"]["items"][0]["count"] == 2
        bob_syms = await client.get(f"{BASE}/candles/symbols", headers=auth("bob"))
        assert bob_syms.json()["data"]["items"] == []

        # Queue run via BackgroundTasks (drains within ASGITransport response cycle)
        created = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "strat-1",
                "symbol": "EURUSD",
                "timeframe": "M15",
                "initial_balance": "5000.00",
                "spread_points": 10,
                "commission_per_lot": "7.00",
                "slippage_points": 2,
            },
            headers=auth("alice"),
        )
        assert created.status_code == 202
        run_id = created.json()["data"]["run"]["id"]

        fetched = await client.get(f"{BASE}/runs/{run_id}", headers=auth("alice"))
        assert fetched.status_code == 200
        detail = fetched.json()["data"]["run"]
        assert detail["status"] == "completed"
        assert detail["reconciliation_ok"] is True
        assert detail["metrics"]["total_trades"] == 1

        trades = await client.get(f"{BASE}/runs/{run_id}/trades", headers=auth("alice"))
        assert trades.status_code == 200
        assert len(trades.json()["data"]["items"]) == 1

        # Bob is completely isolated
        assert (await client.get(f"{BASE}/runs/{run_id}", headers=auth("bob"))).status_code == 404
        assert (
            await client.get(f"{BASE}/runs/{run_id}/trades", headers=auth("bob"))
        ).status_code == 404
        assert (await client.get(f"{BASE}/runs", headers=auth("bob"))).json()["data"]["items"] == []

        # Bob submits his own run via StubBridgeMarketSource fallback with run_sync=True
        bob_run = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "strat-bob",
                "symbol": "GBPUSD",
                "timeframe": "M15",
                "initial_balance": "3000.00",
                "run_sync": True,
            },
            headers=auth("bob"),
        )
        assert bob_run.status_code == 201
        assert bob_run.json()["data"]["run"]["status"] == "completed"

        # Candle sync endpoints
        sync_res = await client.post(
            f"{BASE}/candles/sync",
            json={
                "symbol": "eurusd",
                "timeframe": "m15",
                "start_date": "2025-12-01T00:00:00Z",
                "end_date": "2026-03-01T00:00:00Z",
            },
            headers=auth("alice"),
        )
        assert sync_res.status_code == 202
        sync_data = sync_res.json()["data"]
        assert sync_data["command_id"] == "sync-alice-1"
        assert sync_data["account_ref"] == "1001@Demo"
        assert sync_data["status"] == "PENDING"
        assert sync_data["symbol"] == "EURUSD"
        assert sync_data["timeframe"] == "M15"

        status_res = await client.get(
            f"{BASE}/candles/sync/sync-alice-1",
            headers=auth("alice"),
        )
        assert status_res.status_code == 200
        assert status_res.json()["data"]["status"] == "PENDING"
        assert status_res.json()["data"]["account_ref"] == "1001@Demo"

        # Bob cannot view Alice's sync command
        assert (
            await client.get(f"{BASE}/candles/sync/sync-alice-1", headers=auth("bob"))
        ).status_code == 404

        # User with no connected EA receives 422
        no_ea = await client.post(
            f"{BASE}/candles/sync",
            json={
                "symbol": "EURUSD",
                "timeframe": "M15",
                "start_date": "2025-12-01T00:00:00Z",
                "end_date": "2026-03-01T00:00:00Z",
            },
            headers=auth("no-ea-user"),
        )
        assert no_ea.status_code == 422


async def test_spec010_benchmarks_cost_sensitivity_and_lazy_trade_context_e2e(mongo_db):
    from backtester_service.adapters.outbound.mongo_repositories import (
        MongoBacktestBenchmarkRepository,
        MongoBacktestTradeRepository,
    )

    runs_repo = MongoBacktestRepository(mongo_db)
    candles_repo = MongoCandleRepository(mongo_db)
    trades_repo = MongoBacktestTradeRepository(mongo_db)
    benchmarks_repo = MongoBacktestBenchmarkRepository(mongo_db)
    await runs_repo.create_indexes()
    await candles_repo.create_indexes()
    await trades_repo.create_indexes()
    await benchmarks_repo.create_indexes()

    app = create_app(
        _make_settings(),
        runs=runs_repo,
        candles=candles_repo,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
        strategies=StubStrategyGateway(),
        market_source=StubBridgeMarketSource(),
    )

    t0 = datetime(2026, 2, 2, 0, 0, tzinfo=UTC)
    bars = [
        Bar(
            time=t0 + timedelta(hours=i),
            open=Decimal("1.1000") + Decimal("0.0001") * i,
            high=Decimal("1.1008") + Decimal("0.0001") * i,
            low=Decimal("1.0994") + Decimal("0.0001") * i,
            close=Decimal("1.1003") + Decimal("0.0001") * i,
            volume=100 + i,
            spread_points=10,
        )
        for i in range(60)
    ]
    await candles_repo.upsert_candles("alice", "EURUSD", "H1", bars)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Ceiling validation: max_spread_to_sl_ratio > 0.25 -> 422
        bad_guard = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "strat-1",
                "symbol": "EURUSD",
                "timeframe": "H1",
                "initial_balance": "5000.00",
                "execution_guards": {"max_spread_to_sl_ratio": 0.30},
            },
            headers=auth("alice"),
        )
        assert bad_guard.status_code == 422

        # Run with Spec 010 config and run_sync=True
        created = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "strat-1",
                "symbol": "EURUSD",
                "timeframe": "H1",
                "initial_balance": "5000.00",
                "spread_points": 10,
                "commission_per_lot": "7.00",
                "slippage_points": 2,
                "start_date": "2026-02-02T00:00:00Z",
                "end_date": "2026-02-05T00:00:00Z",
                "run_sync": True,
                "risk_config": {
                    "sl_mode": "pips",
                    "sl_pips": 20.0,
                    "tp_mode": "rr_multiple",
                    "target_rr": 2.0,
                    "sizing_mode": "risk_pct_equity",
                    "risk_pct": 1.0,
                    "be_trigger_r": 1.0,
                    "be_offset_pips": 1.0,
                },
                "execution_guards": {
                    "max_spread_pips": 3.0,
                    "max_spread_to_sl_ratio": 0.20,
                },
                "validation_config": {
                    "validation_mode": "is_oos_split",
                    "oos_ratio": 0.30,
                    "embargo_bars": 4,
                    "benchmark_config": {"include_buy_and_hold": True, "random_trials": 50},
                },
            },
            headers=auth("alice"),
        )
        assert created.status_code == 201, created.text
        run_data = created.json()["data"]["run"]
        run_id = run_data["id"]
        assert run_data["status"] == "completed"
        assert run_data["data_integrity_passed"] is True
        assert run_data["validation_mode"] == "is_oos_split"
        assert len(run_data["warnings"]) >= 1
        assert run_data["data_integrity"]["bars_count"] == 60
        assert run_data["representative_picks"] is not None
        assert run_data["is_metrics"] is not None
        assert run_data["oos_metrics"] is not None

        # Verify backtest_runs doc keeps trades=[] while backtest_trades stores the trade rows
        raw_run_doc = await mongo_db["backtest_runs"].find_one({"_id": run_id})
        assert raw_run_doc is not None
        assert raw_run_doc["trades"] == []
        assert (
            await mongo_db["backtest_trades"].count_documents(
                {"user_id": "alice", "run_id": run_id}
            )
            >= 1
        )

        # Benchmarks endpoint
        bench_resp = await client.get(f"{BASE}/runs/{run_id}/benchmarks", headers=auth("alice"))
        assert bench_resp.status_code == 200, bench_resp.text
        bench = bench_resp.json()["data"]
        assert bench["run_id"] == run_id
        assert bench["benchmark_suite"]["random_monte_carlo"]["trials"] == 50
        assert bench["period_stability"]["validation_mode"] == "is_oos_split"
        assert len(bench["period_stability"]["periods"]) == 2

        # Cost sensitivity endpoint
        cost_resp = await client.get(
            f"{BASE}/runs/{run_id}/cost-sensitivity", headers=auth("alice")
        )
        assert cost_resp.status_code == 200, cost_resp.text
        cost = cost_resp.json()["data"]["cost_sensitivity"]
        assert len(cost["points"]) == 5

        # Trades + lazy context endpoint
        trades_resp = await client.get(f"{BASE}/runs/{run_id}/trades", headers=auth("alice"))
        assert trades_resp.status_code == 200
        first_trade = trades_resp.json()["data"]["items"][0]
        assert "initial_sl" in first_trade
        assert "r_multiple" in first_trade

        ctx_resp = await client.get(
            f"{BASE}/runs/{run_id}/trades/{first_trade['trade_number']}/context",
            params={"bars_before": 15, "bars_after": 10},
            headers=auth("alice"),
        )
        assert ctx_resp.status_code == 200, ctx_resp.text
        ctx = ctx_resp.json()["data"]
        assert len(ctx["bars"]) <= 200
        assert ctx["trade"]["trade_number"] == first_trade["trade_number"]
        assert ctx["window_truncated"] is False

        # Cross-tenant isolation -> 404 on benchmarks, cost-sensitivity, context
        assert (
            await client.get(f"{BASE}/runs/{run_id}/benchmarks", headers=auth("bob"))
        ).status_code == 404
        assert (
            await client.get(f"{BASE}/runs/{run_id}/cost-sensitivity", headers=auth("bob"))
        ).status_code == 404
        assert (
            await client.get(
                f"{BASE}/runs/{run_id}/trades/{first_trade['trade_number']}/context",
                headers=auth("bob"),
            )
        ).status_code == 404
        assert (
            await client.get(f"{BASE}/runs/{run_id}/trades/9999/context", headers=auth("alice"))
        ).status_code == 404


async def test_favorites_pagination_payoff_ratio_and_params_override_e2e(mongo_db):
    from backtester_service.adapters.outbound.mongo_repositories import (
        MongoBacktestBenchmarkRepository,
        MongoBacktestTradeRepository,
    )

    class CapturingStrategyGateway(StubStrategyGateway):
        def __init__(self) -> None:
            self.last_params_override = None

        async def compute_signals(
            self,
            user_id: str,
            strategy_id: str,
            version_id: str,
            bars: list[Bar],
            params_override=None,
        ) -> list[CausalSignal]:
            self.last_params_override = params_override
            return [
                CausalSignal(
                    bar_index=i,
                    time=b.time,
                    desired_side="BUY" if i % 4 == 0 else "SELL" if i % 4 == 2 else None,
                    volume_lots=Decimal("0.10"),
                    sl_distance=Decimal("0.0005"),
                    tp_distance=Decimal("0.0010"),
                )
                for i, b in enumerate(bars)
            ]

    runs_repo = MongoBacktestRepository(mongo_db)
    candles_repo = MongoCandleRepository(mongo_db)
    trades_repo = MongoBacktestTradeRepository(mongo_db)
    benchmarks_repo = MongoBacktestBenchmarkRepository(mongo_db)
    await runs_repo.create_indexes()
    await candles_repo.create_indexes()
    await trades_repo.create_indexes()
    await benchmarks_repo.create_indexes()

    gateway = CapturingStrategyGateway()
    app = create_app(
        _make_settings(),
        runs=runs_repo,
        candles=candles_repo,
        trades_repo=trades_repo,
        benchmarks_repo=benchmarks_repo,
        strategies=gateway,
        market_source=StubBridgeMarketSource(),
    )

    t0 = datetime(2026, 2, 2, 0, 0, tzinfo=UTC)
    bars = []
    for i in range(40):
        step = Decimal("0.0002") if i % 3 != 0 else Decimal("-0.0008")
        base_price = Decimal("1.1000") + step * (i % 5)
        bars.append(
            Bar(
                time=t0 + timedelta(hours=i),
                open=base_price,
                high=base_price + Decimal("0.0012"),
                low=base_price - Decimal("0.0012"),
                close=base_price + Decimal("0.0003"),
                volume=100 + i,
                spread_points=10,
            )
        )
    await candles_repo.upsert_candles("alice", "EURUSD", "H1", bars)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "strat-1",
                "symbol": "EURUSD",
                "timeframe": "H1",
                "initial_balance": "5000.00",
                "start_date": "2026-02-02T00:00:00Z",
                "end_date": "2026-02-04T00:00:00Z",
                "run_sync": True,
                "params_override": {"fast_period": 3},
            },
            headers=auth("alice"),
        )
        assert r1.status_code == 201, r1.text
        run1 = r1.json()["data"]["run"]
        run1_id = run1["id"]
        assert run1["params"] == {"fast_period": 3, "slow_period": 12}
        assert gateway.last_params_override == {"fast_period": 3, "slow_period": 12}
        assert run1["is_favorite"] is False
        assert run1["start_date"] is not None
        assert run1["end_date"] is not None
        assert "payoff_ratio" in run1["metrics"]

        r2 = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "strat-1",
                "symbol": "EURUSD",
                "timeframe": "H1",
                "initial_balance": "5000.00",
                "run_sync": True,
            },
            headers=auth("alice"),
        )
        assert r2.status_code == 201
        run2_id = r2.json()["data"]["run"]["id"]

        # DB-level pagination on trades
        page1 = await client.get(
            f"{BASE}/runs/{run1_id}/trades",
            params={"page": 1, "page_size": 2},
            headers=auth("alice"),
        )
        assert page1.status_code == 200
        p1_data = page1.json()["data"]
        assert len(p1_data["items"]) <= 2
        assert p1_data["pagination"]["page"] == 1
        assert p1_data["pagination"]["page_size"] == 2
        total_trades = p1_data["pagination"]["total_items"]
        assert total_trades >= 3
        assert p1_data["items"][0]["trade_number"] == 1
        assert p1_data["items"][1]["trade_number"] == 2

        page2 = await client.get(
            f"{BASE}/runs/{run1_id}/trades",
            params={"page": 2, "page_size": 2},
            headers=auth("alice"),
        )
        assert page2.status_code == 200
        assert page2.json()["data"]["items"][0]["trade_number"] == 3

        # Favorite toggle + favorites_only filter + cross-tenant 404
        fav = await client.patch(
            f"{BASE}/runs/{run1_id}/favorite",
            json={"is_favorite": True},
            headers=auth("alice"),
        )
        assert fav.status_code == 200, fav.text
        assert fav.json()["data"]["run"]["is_favorite"] is True

        assert (
            await client.patch(
                f"{BASE}/runs/{run1_id}/favorite",
                json={"is_favorite": True},
                headers=auth("bob"),
            )
        ).status_code == 404

        all_listed = await client.get(f"{BASE}/runs", headers=auth("alice"))
        assert all_listed.status_code == 200
        all_items = all_listed.json()["data"]["items"]
        assert {item["id"] for item in all_items} == {run1_id, run2_id}
        summary_by_id = {item["id"]: item for item in all_items}
        assert summary_by_id[run1_id]["is_favorite"] is True
        assert summary_by_id[run1_id]["start_date"] is not None
        assert summary_by_id[run1_id]["end_date"] is not None

        fav_listed = await client.get(
            f"{BASE}/runs",
            params={"favorites_only": "true"},
            headers=auth("alice"),
        )
        assert fav_listed.status_code == 200
        fav_items = fav_listed.json()["data"]["items"]
        assert [item["id"] for item in fav_items] == [run1_id]

        # Legacy doc hydration without is_favorite / payoff_ratio
        await mongo_db["backtest_runs"].update_one(
            {"_id": run2_id},
            {"$unset": {"is_favorite": "", "metrics.payoff_ratio": ""}},
        )
        legacy_fetched = await client.get(f"{BASE}/runs/{run2_id}", headers=auth("alice"))
        assert legacy_fetched.status_code == 200
        assert legacy_fetched.json()["data"]["run"]["is_favorite"] is False
        assert legacy_fetched.json()["data"]["run"]["metrics"]["payoff_ratio"] is None

        # Internal rigor endpoint requires service key and returns rigor summary
        no_key = await client.get(
            f"{BASE}/internal/runs/rigor",
            params={"user_id": "alice", "strategy_id": "strat-1", "version_id": "ver-1"},
        )
        assert no_key.status_code == 403
        rigor_resp = await client.get(
            f"{BASE}/internal/runs/rigor",
            params={"user_id": "alice", "strategy_id": "strat-1", "version_id": "ver-1"},
            headers={"X-Service-Key": SERVICE_KEY},
        )
        assert rigor_resp.status_code == 200, rigor_resp.text
        assert rigor_resp.json()["data"]["run"]["strategy_version_id"] == "ver-1"
