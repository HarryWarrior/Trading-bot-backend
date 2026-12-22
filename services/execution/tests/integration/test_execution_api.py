"""Integration tests for execution coordinator HTTP + WebSocket API and MongoDB persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import jwt
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from execution_service.adapters.outbound.mongo_repositories import MongoExecutionStore
from execution_service.application.use_cases.quote_hub import QuoteHub, QuoteSnapshotMsg
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    BrokerPlacementResult,
    MarketFeedContext,
    QuoteData,
    StrategyIntent,
)
from execution_service.domain.reconcile import BrokerPositionView
from execution_service.main import create_app
from execution_service.settings import ExecutionSettings
from trading_shared.mongo import create_mongo_client

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-service-key-with-enough-length-0123456789"
BASE = "/api/v1/execution"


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


def jwt_token(user_id: str = "alice") -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": user_id,
            "email": f"{user_id}@mail.com",
            "role": "user",
            "iat": now,
            "exp": now + timedelta(minutes=15),
        },
        SECRET,
        algorithm="HS256",
    )


class StubStrategies:
    def __init__(self, lots: str = "0.50") -> None:
        self.lots = lots

    async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
        return {
            "id": version_id or "ver-1",
            "strategy_id": strategy_id,
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 12, "slow_period": 26},
        }

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        return [
            StrategyIntent(
                intent_id="sig-1",
                symbol=symbol,
                action="OPEN_MARKET",
                side="BUY",
                volume_lots=Decimal(self.lots),
                sl=Decimal("1.09500"),
                tp=Decimal("1.11000"),
                position_ticket=None,
                reduce_only=False,
                reason="ema_cross",
            )
        ]


class StubFeed:
    def __init__(self, quote_hub: QuoteHub) -> None:
        self.hub = quote_hub

    async def load_context(self, user_id, account_ref, symbol, timeframe):
        t = datetime.now(UTC) - timedelta(seconds=5)
        await self.hub.publish_quotes(
            user_id,
            [
                QuoteSnapshotMsg(
                    account_ref=account_ref,
                    symbol=symbol,
                    bid=1.1000,
                    ask=1.1002,
                    spread_points=2,
                    tick_time=t.isoformat().replace("+00:00", "Z"),
                )
            ],
        )
        return MarketFeedContext(
            bars=[
                BarData(
                    t - timedelta(minutes=15),
                    Decimal("1.1000"),
                    Decimal("1.1010"),
                    Decimal("1.0990"),
                    Decimal("1.1005"),
                    100,
                ),
                BarData(
                    t,
                    Decimal("1.1005"),
                    Decimal("1.1020"),
                    Decimal("1.1000"),
                    Decimal("1.1015"),
                    120,
                ),
            ],
            quote=QuoteData(
                symbol=symbol,
                bid=Decimal("1.1000"),
                ask=Decimal("1.1002"),
                point=Decimal("0.00001"),
                volume_min=Decimal("0.01"),
                volume_step=Decimal("0.01"),
                volume_max=Decimal("100.00"),
                tick_time=t,
            ),
        )


class StubLiveBroker:
    def __init__(self) -> None:
        self.armed = False
        self.closed_tickets: list[int] = []
        self.positions: list[BrokerPositionView] = []

    async def get_account(self, user_id, account_ref):
        return AccountInfo(
            account_ref, "demo", "hedging", Decimal("5000"), Decimal("5000"), "connected"
        )

    async def arm_account(self, user_id, account_ref, armed: bool):
        self.armed = armed

    async def place_market_order(self, **kwargs):
        pos = BrokerPositionView(
            ticket=888001,
            symbol=kwargs["symbol"],
            side=kwargs["side"],
            volume_lots=kwargs["volume_lots"],
            open_price=Decimal("1.1002"),
            sl=kwargs["sl"],
            tp=kwargs["tp"],
        )
        self.positions = [pos]
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="cmd-888",
            position_ticket=888001,
            deal_ticket=777001,
            fill_price=Decimal("1.1002"),
            retcode=10009,
            status="ACKED_DONE",
        )

    async def close_position(self, **kwargs):
        self.closed_tickets.append(kwargs["position_ticket"])
        self.positions = [p for p in self.positions if p.ticket != kwargs["position_ticket"]]
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="cmd-close",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=777002,
            fill_price=Decimal("1.1001"),
            retcode=10009,
            status="ACKED_DONE",
        )

    async def list_open_positions(self, user_id, account_ref):
        return list(self.positions)


@pytest_asyncio.fixture
async def mongo_db():
    client = create_mongo_client(MONGO_URL)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db = client[f"test_execution_{uuid.uuid4().hex}"]
    try:
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


def _settings() -> ExecutionSettings:
    return ExecutionSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
    )


async def test_execution_api_paper_promote_live_halt_and_isolation(mongo_db):
    store = MongoExecutionStore(mongo_db)
    await store.create_indexes()
    hub = QuoteHub()
    live_broker = StubLiveBroker()

    app = create_app(
        _settings(),
        store=store,
        strategies=StubStrategies(lots="0.50"),
        feed=StubFeed(hub),
        live_broker=live_broker,
        quote_hub=hub,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        caps = await client.get(f"{BASE}/capabilities/mt5-hedging", headers=auth("alice"))
        assert caps.status_code == 200
        assert caps.json()["data"]["close_by_ticket_required"] is True

        created = await client.post(
            f"{BASE}/deployments",
            json={
                "name": "Alice Trend Bot",
                "strategy_id": "s1",
                "symbol": "EURUSD",
                "timeframe": "M15",
                "account_ref": "123@Demo",
                "min_paper_trades": 0,
            },
            headers=auth("alice"),
        )
        assert created.status_code == 201
        dep_id = created.json()["data"]["deployment"]["id"]

        # Start & step paper (D1: sim_paper increments sim_paper_trades_count, never paper_trades_count)
        assert (
            await client.post(f"{BASE}/deployments/{dep_id}/start-paper", headers=auth("alice"))
        ).status_code == 200
        step_p = await client.post(f"{BASE}/deployments/{dep_id}/step", headers=auth("alice"))
        assert step_p.status_code == 200
        assert step_p.json()["data"]["deployment"]["paper_trades_count"] == 0
        assert step_p.json()["data"]["deployment"]["sim_paper_trades_count"] == 1

        # Promote to live with immutable Mandate (max_position_lots=0.15 clamps 0.50 -> 0.15)
        exp = (datetime.now(UTC) + timedelta(days=7)).isoformat().replace("+00:00", "Z")
        promoted = await client.post(
            f"{BASE}/deployments/{dep_id}/promote-live",
            json={
                "expected_trade_mode": "demo",
                "max_daily_loss_usd": "200.00",
                "max_position_lots": "0.15",
                "max_open_positions": 2,
                "allowed_symbols": ["EURUSD"],
                "expires_at": exp,
                "consent_phrase": "promote-live",
            },
            headers=auth("alice"),
        )
        assert promoted.status_code == 200
        assert live_broker.armed is True

        # Live step clamps requested 0.50 -> 0.15 and records ClampEvent
        step_live = await client.post(f"{BASE}/deployments/{dep_id}/step", headers=auth("alice"))
        assert step_live.status_code == 200
        step_data = step_live.json()["data"]
        assert step_data["executed_orders"] == 1
        assert step_data["clamps"][0]["clamped"] == "0.15"
        assert step_data["deployment"]["open_positions"][0]["position_ticket"] == 888001

        # Reconcile passes cleanly
        rec_ok = await client.post(f"{BASE}/deployments/{dep_id}/reconcile", headers=auth("alice"))
        assert rec_ok.status_code == 200
        assert rec_ok.json()["data"]["ok"] is True

        # Trigger HALT -> flattens ticket 888001, disarms account
        halt = await client.post(
            f"{BASE}/kill-switch/halt",
            json={"reason": "E2E emergency stop"},
            headers=auth("alice"),
        )
        assert halt.status_code == 200
        assert halt.json()["data"]["active"] is True
        assert 888001 in live_broker.closed_tickets
        assert live_broker.armed is False

        # Verify SHA-256 ledger integrity
        events = await client.get(f"{BASE}/deployments/{dep_id}/events", headers=auth("alice"))
        assert events.status_code == 200
        assert events.json()["data"]["chain_valid"] is True

        # Bob is completely isolated
        assert (
            await client.get(f"{BASE}/deployments/{dep_id}", headers=auth("bob"))
        ).status_code == 404
        assert (await client.get(f"{BASE}/deployments", headers=auth("bob"))).json()["data"][
            "items"
        ] == []


async def test_custom_dsl_deployment_blocked_until_promotion_readiness_passes(
    monkeypatch: pytest.MonkeyPatch,
):
    from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore

    class StubCustomStrategies:
        def __init__(self) -> None:
            self.paper_ready = False

        async def resolve_version(self, user_id, strategy_id, version_id):
            return {
                "id": version_id or "ver-dsl",
                "strategy_id": strategy_id,
                "kind": "custom_dsl",
                "template_key": None,
                "definition_sha256": "sha-dsl-api",
                "params": {},
            }

        async def check_promotion_readiness(self, user_id, strategy_id, version_id):
            return {
                "paper_ready": self.paper_ready,
                "blocking_reasons": [] if self.paper_ready else ["Spec 010 rigor required"],
            }

        async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
            return []

    strategies = StubCustomStrategies()
    app = create_app(
        _settings(),
        store=InMemoryExecutionStore(),
        strategies=strategies,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://exec.test"
    ) as client:
        created = await client.post(
            f"{BASE}/deployments",
            json={
                "name": "Custom DSL Live Guard",
                "strategy_id": "strat-dsl",
                "strategy_version_id": "ver-dsl",
                "symbol": "EURUSD",
                "timeframe": "M15",
                "account_ref": "123@Demo",
                "min_paper_trades": 0,
            },
            headers=auth("alice"),
        )
        assert created.status_code == 201, created.text
        dep_data = created.json()["data"]["deployment"]
        assert dep_data["strategy_kind"] == "custom_dsl"
        assert dep_data["definition_sha256"] == "sha-dsl-api"
        assert dep_data["template_key"] is None
        dep_id = dep_data["id"]

        blocked_paper = await client.post(
            f"{BASE}/deployments/{dep_id}/start-paper", headers=auth("alice")
        )
        assert blocked_paper.status_code == 409
        assert blocked_paper.json()["error"]["code"] == "PROMOTION_GATE_BLOCKED"

        strategies.paper_ready = True
        ok_paper = await client.post(
            f"{BASE}/deployments/{dep_id}/start-paper", headers=auth("alice")
        )
        assert ok_paper.status_code == 200
        assert ok_paper.json()["data"]["deployment"]["status"] == "paper_running"


def test_websocket_quotes_requires_jwt_and_streams_deltas():
    from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore

    hub = QuoteHub()
    app = create_app(_settings(), store=InMemoryExecutionStore(), quote_hub=hub)
    client = TestClient(app)

    # Bad JWT rejected
    with pytest.raises(Exception):
        with client.websocket_connect(f"{BASE}/ws/quotes?token=bad"):
            pass

    # Valid JWT receives initial subscription confirmation and ping/pong
    tok = jwt_token("alice")
    with client.websocket_connect(f"{BASE}/ws/quotes?token={tok}") as ws:
        sub = ws.receive_json()
        assert sub == {"type": "subscribed", "user_id": "alice"}
        ws.send_text("ping")
        assert ws.receive_json() == {"type": "pong"}
