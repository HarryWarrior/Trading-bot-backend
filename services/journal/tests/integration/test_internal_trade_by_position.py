"""HTTP + Mongo integration tests for GET /api/v1/journal/internal/trades/by-position."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

from journal_service.main import create_app
from journal_service.settings import JournalSettings

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-ingest-service-key-with-enough-length-0123456789"
BASE = "/api/v1/journal"
ACCOUNT = "real-101@Live-Server"
KEY = {"X-Service-Key": SERVICE_KEY}


def _auth(user_id: str) -> dict[str, str]:
    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "email": f"{user_id}@mail.com",
        "role": "user",
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


@pytest.fixture
def client():
    sync_client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=1000)
    try:
        sync_client.admin.command("ping")
    except Exception:
        sync_client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    name = f"test_journal_lookup_{uuid.uuid4().hex}"
    settings = JournalSettings(
        _env_file=None,
        environment="test",
        mongodb_url=MONGO_URL,
        database_name=name,
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
    )
    try:
        with TestClient(create_app(settings)) as test_client:
            yield test_client
    finally:
        sync_client.drop_database(name)
        sync_client.close()


def _ingest_closed_trade(client: TestClient, *, user_id: str, account_ref: str, position_id: int):
    deals = [
        {
            "ticket": position_id * 10 + 1,
            "position_id": position_id,
            "time": "2026-12-21T10:00:00Z",
            "type": 0,
            "entry": 0,
            "symbol": "XAUUSD.pro",
            "volume": "0.20",
            "price": "2600.00",
            "commission": "-1.50",
            "swap": "0",
            "profit": "0",
            "sl": "2590.00",
            "tp": "2620.00",
            "comment": "TB:cmd-1",
        },
        {
            "ticket": position_id * 10 + 2,
            "position_id": position_id,
            "time": "2026-12-21T12:00:00Z",
            "type": 1,
            "entry": 1,
            "symbol": "XAUUSD.pro",
            "volume": "0.20",
            "price": "2590.00",
            "commission": "-1.50",
            "swap": "-0.50",
            "fee": "0",
            "profit": "-200.00",
            "comment": "sl 2590.00",
        },
    ]
    resp = client.post(
        f"{BASE}/ingest/deals",
        json={"user_id": user_id, "account_ref": account_ref, "deals": deals},
        headers=KEY,
    )
    assert resp.status_code == 200


def test_internal_lookup_requires_valid_service_key(client: TestClient) -> None:
    resp_missing = client.get(
        f"{BASE}/internal/trades/by-position",
        params={"user_id": "alice", "account_ref": ACCOUNT, "position_id": "77"},
        headers=_auth("alice"),
    )
    assert resp_missing.status_code == 403
    assert resp_missing.json()["error"]["code"] == "FORBIDDEN"

    resp_bad = client.get(
        f"{BASE}/internal/trades/by-position",
        params={"user_id": "alice", "account_ref": ACCOUNT, "position_id": "77"},
        headers={"X-Service-Key": "wrong" * 10},
    )
    assert resp_bad.status_code == 403


def test_internal_lookup_returns_mt5_trade_and_404_cross_tenant_or_missing(
    client: TestClient,
) -> None:
    _ingest_closed_trade(client, user_id="alice", account_ref=ACCOUNT, position_id=9001)

    ok_resp = client.get(
        f"{BASE}/internal/trades/by-position",
        params={"user_id": "alice", "account_ref": ACCOUNT, "position_id": "9001"},
        headers=KEY,
    )
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert body["success"] is True
    trade = body["data"]["trade"]
    assert trade["position_id"] == "9001"
    assert trade["account_ref"] == ACCOUNT
    assert trade["source"] == "mt5"
    assert trade["net"] == -203.5
    assert trade["profit"] == -200.0
    assert trade["commission"] == -3.0
    assert trade["swap"] == -0.5

    # Cross-tenant returns 404
    cross_resp = client.get(
        f"{BASE}/internal/trades/by-position",
        params={"user_id": "bob", "account_ref": ACCOUNT, "position_id": "9001"},
        headers=KEY,
    )
    assert cross_resp.status_code == 404

    # Wrong account_ref returns 404
    acct_resp = client.get(
        f"{BASE}/internal/trades/by-position",
        params={"user_id": "alice", "account_ref": "other-acct", "position_id": "9001"},
        headers=KEY,
    )
    assert acct_resp.status_code == 404

    # Missing position_id returns 404
    miss_resp = client.get(
        f"{BASE}/internal/trades/by-position",
        params={"user_id": "alice", "account_ref": ACCOUNT, "position_id": "999999"},
        headers=KEY,
    )
    assert miss_resp.status_code == 404
