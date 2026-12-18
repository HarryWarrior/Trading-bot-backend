"""Integration tests for internal service-key backtest run detail endpoint."""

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


def _auth(user_id: str = "alice") -> dict[str, str]:
    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "email": f"{user_id}@mail.com",
        "role": "user",
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


class _StubStrategies:
    async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
        return {
            "id": version_id or "ver-1",
            "strategy_id": strategy_id,
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 5, "slow_period": 12},
        }

    async def compute_signals(self, user_id, strategy_id, version_id, bars, params_override=None):
        return [
            CausalSignal(
                bar_index=i,
                time=b.time,
                desired_side="BUY" if i == 0 else None,
                volume_lots=Decimal("0.10"),
                sl_distance=Decimal("0.0050"),
                tp_distance=Decimal("0.0100"),
            )
            for i, b in enumerate(bars)
        ]


class _StubBridge:
    async def load_candles(self, user_id, *, symbol, timeframe, start=None, end=None):
        return []

    async def list_available_symbols(self, user_id):
        return []

    async def request_candle_sync(self, **kwargs):
        return {"command_id": "cmd-1", "account_ref": "a", "status": "PENDING"}

    async def get_sync_status(self, user_id, command_id):
        return {"command_id": command_id, "status": "PENDING", "message": "", "account_ref": "a"}


@pytest_asyncio.fixture
async def mongo_db():
    client = create_mongo_client(MONGO_URL)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db = client[f"test_backtester_int_{uuid.uuid4().hex}"]
    try:
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


async def test_internal_run_detail_requires_service_key_and_scopes_user(mongo_db):
    run_repo = MongoBacktestRepository(mongo_db)
    candle_repo = MongoCandleRepository(mongo_db)
    await run_repo.create_indexes()
    await candle_repo.create_indexes()

    t0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    bars = [
        Bar(
            t0 + timedelta(minutes=15 * i),
            Decimal("1.1000"),
            Decimal("1.1020"),
            Decimal("1.0990"),
            Decimal("1.1010"),
            100,
        )
        for i in range(6)
    ]
    await candle_repo.upsert_candles("alice", "EURUSD", "M15", bars)

    settings = BacktesterSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
    )
    app = create_app(
        settings,
        runs=run_repo,
        candles=candle_repo,
        strategies=_StubStrategies(),
        market_source=_StubBridge(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            f"{BASE}/runs",
            json={
                "strategy_id": "s1",
                "symbol": "EURUSD",
                "timeframe": "M15",
                "initial_balance": "5000.00",
                "run_sync": True,
                "risk_config": {
                    "sl_mode": "pips",
                    "sl_pips": 20,
                    "sizing_mode": "fixed_lots",
                    "fixed_lots": 0.1,
                },
            },
            headers=_auth("alice"),
        )
        assert created.status_code == 201
        run_id = created.json()["data"]["run"]["id"]

        # Without service key -> 403
        no_key = await client.get(f"{BASE}/internal/runs/{run_id}", params={"user_id": "alice"})
        assert no_key.status_code == 403

        # With valid service key & alice -> 200 with full detail
        ok_resp = await client.get(
            f"{BASE}/internal/runs/{run_id}",
            params={"user_id": "alice"},
            headers={"X-Service-Key": SERVICE_KEY},
        )
        assert ok_resp.status_code == 200
        detail = ok_resp.json()["data"]["run"]
        assert detail["id"] == run_id
        assert detail["risk_config"]["sl_mode"] == "pips"

        # Cross-tenant bob -> 404
        bob_resp = await client.get(
            f"{BASE}/internal/runs/{run_id}",
            params={"user_id": "bob"},
            headers={"X-Service-Key": SERVICE_KEY},
        )
        assert bob_resp.status_code == 404
