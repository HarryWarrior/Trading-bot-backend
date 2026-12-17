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
        self, user_id: str, strategy_id: str, version_id: str, bars: list[Bar]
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
