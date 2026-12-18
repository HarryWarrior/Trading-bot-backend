"""Integration tests for Spec 016 broker_demo endpoints, sandbox 403, and 404 isolation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import jwt
import pytest
import pytest_asyncio

from execution_service.adapters.outbound.mongo_repositories import MongoExecutionStore
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    BrokerPlacementResult,
    MarketFeedContext,
    QuoteData,
)
from execution_service.main import create_app
from execution_service.settings import ExecutionSettings
from trading_shared.mongo import create_mongo_client

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-service-key-with-enough-length-0123456789"
BASE = "/api/v1/execution"


def _auth(user_id: str = "alice", account_kind: str = "standard") -> dict[str, str]:
    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "email": f"{user_id}@mail.com",
        "role": "user",
        "account_kind": account_kind,
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


class _StubStrategies:
    async def resolve_version(self, user_id, strategy_id, version_id):
        return {
            "id": version_id or "ver-1",
            "strategy_id": strategy_id,
            "kind": "template",
            "template_key": "ema_atr_trend",
            "warmup_bars": 20,
            "params": {"fast_period": 12, "slow_period": 26},
        }

    async def check_promotion_readiness(self, user_id, strategy_id, version_id):
        return {"paper_ready": True, "live_ready": False, "blocking_reasons": []}

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        return []


class _StubBacktester:
    def __init__(self, run_doc: dict) -> None:
        self.run_doc = run_doc

    async def get_run(self, user_id: str, run_id: str):
        if user_id != "alice" or run_id != self.run_doc["id"]:
            return None
        return self.run_doc


class _StubFeed:
    async def load_context(self, user_id, account_ref, symbol, timeframe):
        t0 = datetime.now(UTC) - timedelta(seconds=10)
        bars = [
            BarData(
                time=t0 - timedelta(minutes=15 * i),
                open=Decimal("2650.00"),
                high=Decimal("2652.00"),
                low=Decimal("2649.00"),
                close=Decimal("2651.00"),
                volume=100,
            )
            for i in range(30)
        ]
        bars.reverse()
        return MarketFeedContext(
            bars=bars,
            quote=QuoteData(
                symbol=symbol,
                bid=Decimal("2651.00"),
                ask=Decimal("2651.20"),
                point=Decimal("0.01"),
                volume_min=Decimal("0.01"),
                volume_step=Decimal("0.01"),
                volume_max=Decimal("100.00"),
                tick_time=t0,
                contract_size=Decimal("100"),
                tick_size=Decimal("0.01"),
                tick_value=Decimal("1.00"),
            ),
        )


class _StubBroker:
    def __init__(self, trade_mode: str = "demo") -> None:
        self.trade_mode = trade_mode

    async def get_account(self, user_id, account_ref):
        return AccountInfo(
            account_ref=account_ref,
            trade_mode=self.trade_mode,
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=False,
            last_heartbeat_at=datetime.now(UTC) - timedelta(seconds=5),
        )

    async def arm_account(self, user_id, account_ref, armed):
        pass

    async def place_market_order(self, **kwargs):
        raise NotImplementedError

    async def close_position(self, **kwargs):
        raise NotImplementedError

    async def list_open_positions(self, user_id, account_ref):
        return []

    async def list_symbols(self, user_id, account_ref):
        return [
            QuoteData(
                symbol="GOLD",
                bid=Decimal("2651.00"),
                ask=Decimal("2651.20"),
                point=Decimal("0.01"),
                volume_min=Decimal("0.01"),
                volume_step=Decimal("0.01"),
                volume_max=Decimal("100.00"),
                tick_time=datetime.now(UTC),
                contract_size=Decimal("100"),
                tick_size=Decimal("0.01"),
                tick_value=Decimal("1.00"),
            )
        ]

    async def fetch_candles(self, **kwargs):
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="b-fetch-1",
            position_ticket=None,
            deal_ticket=None,
            fill_price=None,
            status="PENDING",
        )

    async def flatten_all(self, **kwargs):
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="b-flat-1",
            position_ticket=None,
            deal_ticket=None,
            fill_price=None,
            status="PENDING",
        )


@pytest_asyncio.fixture
async def mongo_db():
    client = create_mongo_client(MONGO_URL)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db = client[f"test_exec_demo_{uuid.uuid4().hex}"]
    try:
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


async def test_broker_demo_http_flow_sandbox_403_and_cross_tenant_404(mongo_db):
    store = MongoExecutionStore(mongo_db)
    await store.create_indexes()
    run_doc = {
        "id": "run-demo-1",
        "strategy_id": "s1",
        "strategy_version_id": "ver-1",
        "template_key": "ema_atr_trend",
        "strategy_kind": "template",
        "symbol": "XAUUSD",
        "timeframe": "H1",
        "status": "completed",
        "params": {"fast_period": 12, "slow_period": 26},
        "spread_points": 20,
        "slippage_points": 2,
        "risk_config": {
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "tp_mode": "rr_multiple",
            "target_rr": 2.0,
            "sizing_mode": "risk_pct_equity",
            "risk_pct": 1.0,
        },
        "execution_guards": {"max_spread_to_sl_ratio": 0.15},
        "metrics": {
            "total_trades": 20,
            "win_rate_pct": 55.0,
            "avg_r": 0.5,
            "expectancy_r": 0.5,
            "profit_factor": 1.8,
            "cagr_pct": 15.0,
            "max_drawdown_pct": 6.0,
        },
    }

    settings = ExecutionSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
        runner_enabled=False,
    )
    app = create_app(
        settings,
        store=store,
        strategies=_StubStrategies(),
        backtester=_StubBacktester(run_doc),
        feed=_StubFeed(),
        live_broker=_StubBroker("demo"),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Discovery sandbox account blocked with 403
        sb = await client.get(
            f"{BASE}/deployments", headers=_auth("alice", account_kind="discovery_sandbox")
        )
        assert sb.status_code == 403
        assert sb.json()["error"]["code"] == "SANDBOX_EXECUTION_FORBIDDEN"

        # 1-click from-backtest deployment
        created = await client.post(
            f"{BASE}/deployments/from-backtest/run-demo-1",
            json={"account_ref": "123@Demo", "broker_symbol": "GOLD"},
            headers=_auth("alice"),
        )
        assert created.status_code == 201
        dep = created.json()["data"]["deployment"]
        dep_id = dep["id"]
        assert dep["canonical_symbol"] == "XAUUSD"
        assert dep["broker_symbol"] == "GOLD"
        assert dep["min_paper_trades"] == 20
        assert 200000 <= dep["magic_number"] <= 999999

        # Preflight 7 checks
        pf = await client.get(f"{BASE}/deployments/{dep_id}/preflight", headers=_auth("alice"))
        assert pf.status_code == 200
        assert pf.json()["data"]["ready"] is True
        assert len(pf.json()["data"]["checks"]) == 7

        # Sync candles
        sync = await client.post(
            f"{BASE}/deployments/{dep_id}/preflight/sync-candles", headers=_auth("alice")
        )
        assert sync.status_code == 202
        assert len(sync.json()["data"]["jobs"]) == 1

        # Start broker demo
        started = await client.post(
            f"{BASE}/deployments/{dep_id}/start-broker-demo",
            json={
                "max_daily_loss_usd": "200.00",
                "max_position_lots": "0.50",
                "max_open_positions": 2,
                "max_consecutive_losses": 3,
            },
            headers=_auth("alice"),
        )
        assert started.status_code == 200
        assert started.json()["data"]["deployment"]["status"] == "demo_running"

        # Parity report
        parity = await client.get(f"{BASE}/deployments/{dep_id}/parity", headers=_auth("alice"))
        assert parity.status_code == 200
        assert parity.json()["data"]["status"] == "in_sync"

        # Flatten
        flat = await client.post(f"{BASE}/deployments/{dep_id}/flatten", headers=_auth("alice"))
        assert flat.status_code == 200
        assert flat.json()["data"]["deployment"]["status"] == "paused"

        # Cross-tenant 404 isolation for bob
        assert (
            await client.get(f"{BASE}/deployments/{dep_id}/preflight", headers=_auth("bob"))
        ).status_code == 404
        assert (
            await client.get(f"{BASE}/deployments/{dep_id}/parity", headers=_auth("bob"))
        ).status_code == 404
        assert (
            await client.post(f"{BASE}/deployments/{dep_id}/flatten", headers=_auth("bob"))
        ).status_code == 404
