"""Integration tests for mt5-bridge /accounts/{ref}/symbols, magic filtering, and v2.1 telemetry."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
import pytest_asyncio

from mt5_bridge_service.adapters.outbound.mongo_accounts import MongoAccountRepository
from mt5_bridge_service.adapters.outbound.mongo_commands import MongoCommandRepository
from mt5_bridge_service.adapters.outbound.mongo_markets import MongoMarketRepository
from mt5_bridge_service.adapters.outbound.mongo_tokens import MongoTokenRepository
from mt5_bridge_service.main import create_app
from mt5_bridge_service.settings import BridgeSettings
from trading_shared.mongo import create_mongo_client

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-service-key-with-enough-length-0123456789"
BASE = "/api/v1/mt5-bridge"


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


@pytest_asyncio.fixture
async def mongo_db():
    client = create_mongo_client(MONGO_URL)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db = client[f"test_bridge_v21_{uuid.uuid4().hex}"]
    try:
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


async def test_symbols_endpoint_magic_filter_and_v21_telemetry(mongo_db):
    tokens = MongoTokenRepository(mongo_db)
    accounts = MongoAccountRepository(mongo_db)
    markets = MongoMarketRepository(mongo_db)
    commands = MongoCommandRepository(mongo_db)
    await tokens.create_indexes()
    await accounts.create_indexes()
    await markets.create_indexes()
    await commands.create_indexes()

    settings = BridgeSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
        journal_url="http://localhost:8002",
    )
    app = create_app(
        settings,
        tokens=tokens,
        accounts=accounts,
        markets=markets,
        commands=commands,
    )

    now = datetime.now(UTC)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        tok = (
            await client.post(f"{BASE}/tokens", json={"name": "v2.1 EA"}, headers=_auth("alice"))
        ).json()["data"]["plaintext_token"]
        ea_headers = {"Authorization": f"Bearer {tok}"}

        hb = await client.post(
            f"{BASE}/ingest/heartbeat",
            json={
                "account_login": 5039281,
                "server": "MetaQuotes-Demo",
                "balance": "5000.00",
                "equity": "5000.00",
                "trade_mode": "demo",
                "margin_mode": "hedging",
                "order_execution_enabled": True,
                "allow_real_execution": False,
            },
            headers=ea_headers,
        )
        assert hb.status_code == 200
        assert hb.json()["data"]["account"]["order_execution_enabled"] is True
        assert hb.json()["data"]["account"]["allow_real_execution"] is False

        mkt = await client.post(
            f"{BASE}/ingest/market",
            json={
                "account_login": 5039281,
                "server": "MetaQuotes-Demo",
                "candles": [],
                "quotes": [
                    {
                        "symbol": "GOLD",
                        "bid": "2650.00",
                        "ask": "2650.25",
                        "spread_points": 25,
                        "point": "0.01",
                        "contract_size": "100",
                        "tick_size": "0.01",
                        "tick_value": "1.00",
                        "volume_min": "0.01",
                        "volume_step": "0.01",
                        "volume_max": "50.00",
                        "stops_level": 10,
                        "freeze_level": 5,
                        "market_open": True,
                        "tick_time": now.isoformat().replace("+00:00", "Z"),
                    }
                ],
            },
            headers=ea_headers,
        )
        assert mkt.status_code == 200

        # Account symbol discovery endpoint
        syms = await client.get(
            f"{BASE}/accounts/5039281@MetaQuotes-Demo/symbols", headers=_auth("alice")
        )
        assert syms.status_code == 200
        data = syms.json()["data"]
        assert data["account_ref"] == "5039281@MetaQuotes-Demo"
        assert data["trade_mode"] == "demo"
        assert len(data["items"]) == 1
        assert data["items"][0]["symbol"] == "GOLD"
        assert data["items"][0]["tick_value"] == 1.0
        assert data["items"][0]["stops_level"] == 10
        assert data["items"][0]["market_open"] is True

        # Cross-tenant 404
        assert (
            await client.get(
                f"{BASE}/accounts/5039281@MetaQuotes-Demo/symbols", headers=_auth("bob")
            )
        ).status_code == 404

        # Ingest positions with two different magic numbers
        pos = await client.post(
            f"{BASE}/ingest/positions",
            json={
                "account_login": 5039281,
                "server": "MetaQuotes-Demo",
                "positions": [
                    {
                        "ticket": 1001,
                        "symbol": "GOLD",
                        "side": "BUY",
                        "volume_lots": "0.10",
                        "open_price": "2650.00",
                        "magic": 200111,
                        "comment": "TB:bot1",
                        "opened_at": now.isoformat().replace("+00:00", "Z"),
                    },
                    {
                        "ticket": 1002,
                        "symbol": "EURUSD",
                        "side": "SELL",
                        "volume_lots": "0.20",
                        "open_price": "1.1000",
                        "magic": 200222,
                        "comment": "TB:bot2",
                        "opened_at": now.isoformat().replace("+00:00", "Z"),
                    },
                ],
            },
            headers=ea_headers,
        )
        assert pos.status_code == 200

        p_magic = await client.get(
            f"{BASE}/positions",
            params={"account_ref": "5039281@MetaQuotes-Demo", "magic": 200111},
            headers=_auth("alice"),
        )
        assert p_magic.status_code == 200
        assert [p["ticket"] for p in p_magic.json()["data"]["items"]] == [1001]

        p_int = await client.get(
            f"{BASE}/internal/accounts/5039281@MetaQuotes-Demo/positions",
            params={"user_id": "alice", "magic": 200222},
            headers={"X-Service-Key": SERVICE_KEY},
        )
        assert p_int.status_code == 200
        assert [p["ticket"] for p in p_int.json()["data"]["items"]] == [1002]
