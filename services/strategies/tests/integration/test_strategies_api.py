"""Integration tests for strategies HTTP API + MongoStrategyRepository."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

from strategies_service.main import create_app
from strategies_service.settings import StrategiesSettings

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-ingest-service-key-with-enough-length-0123456789"
BASE = "/api/v1/strategies"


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


@pytest.fixture
def client():
    sync_client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=1500)
    try:
        sync_client.admin.command("ping")
    except Exception:
        sync_client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db_name = f"test_strategies_{uuid.uuid4().hex}"
    app = create_app(
        StrategiesSettings(
            _env_file=None,
            environment="test",
            mongodb_url=MONGO_URL,
            database_name=db_name,
            jwt_secret_key=SECRET,
            ingest_service_key=SERVICE_KEY,
        )
    )
    try:
        with TestClient(app) as tc:
            yield tc
    finally:
        sync_client.drop_database(db_name)
        sync_client.close()


def test_strategies_lifecycle_and_tenant_isolation(client: TestClient):
    cat = client.get(f"{BASE}/catalog", headers=auth("alice"))
    assert cat.status_code == 200
    items = cat.json()["data"]["items"]
    assert len(items) == 3
    by_key = {item["key"]: item for item in items}
    assert by_key["ema_atr_trend"]["market_regime"] == "trend"
    assert by_key["ema_atr_trend"]["recommended_risk_config"]["target_rr"] == 2.0
    assert by_key["rsi_mean_reversion"]["market_regime"] == "range"
    assert by_key["rsi_mean_reversion"]["recommended_risk_config"]["target_rr"] == 1.5
    assert by_key["london_ny_breakout_rr"]["market_regime"] == "session_breakout"
    assert by_key["london_ny_breakout_rr"]["recommended_risk_config"]["target_rr"] == 2.5

    created = client.post(
        BASE,
        json={
            "name": "EURUSD Trend",
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 5, "slow_period": 12, "atr_period": 4},
        },
        headers=auth("alice"),
    )
    assert created.status_code == 201, created.text
    strat_id = created.json()["data"]["strategy"]["id"]
    v1_id = created.json()["data"]["version"]["id"]

    # Duplicate name for same user -> 409
    dup = client.post(
        BASE,
        json={"name": "EURUSD Trend", "template_key": "ema_atr_trend", "params": {}},
        headers=auth("alice"),
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "DUPLICATE_STRATEGY_NAME"

    # Bob cannot read or version Alice's strategy
    assert client.get(f"{BASE}/{strat_id}", headers=auth("bob")).status_code == 404
    assert (
        client.post(
            f"{BASE}/{strat_id}/versions", json={"params": {}}, headers=auth("bob")
        ).status_code
        == 404
    )
    assert client.get(BASE, headers=auth("bob")).json()["data"]["items"] == []

    # Alice adds v2
    v2 = client.post(
        f"{BASE}/{strat_id}/versions",
        json={"params": {"fast_period": 3, "slow_period": 8, "atr_period": 4}, "notes": "fast"},
        headers=auth("alice"),
    )
    assert v2.status_code == 201
    v2_id = v2.json()["data"]["version"]["id"]
    assert v2.json()["data"]["version"]["version_number"] == 2

    # Internal signals endpoint requires service key
    t0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    closes = ["1.10500"] * 10 + ["1.10100", "1.09900", "1.10300", "1.10900"]
    bars = [
        {
            "time": (t0 + timedelta(minutes=15 * i)).isoformat().replace("+00:00", "Z"),
            "open": c,
            "high": str(float(c) + 0.0005),
            "low": str(float(c) - 0.0005),
            "close": c,
            "volume": 100,
        }
        for i, c in enumerate(closes)
    ]
    unauth = client.post(
        f"{BASE}/internal/signals",
        json={"user_id": "alice", "strategy_id": strat_id, "version_id": v1_id, "bars": bars},
    )
    assert unauth.status_code == 403

    sigs = client.post(
        f"{BASE}/internal/signals",
        json={"user_id": "alice", "strategy_id": strat_id, "version_id": v2_id, "bars": bars},
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert sigs.status_code == 200, sigs.text
    assert len(sigs.json()["data"]["signals"]) == len(bars)
    assert any(s["desired_side"] == "BUY" for s in sigs.json()["data"]["signals"])


def test_trailing_slash_collection_routes_do_not_redirect(client: TestClient):
    created = client.post(
        f"{BASE}/",
        json={"name": "Trailing Slash Strategy", "template_key": "ema_atr_trend", "params": {}},
        headers=auth("alice"),
        follow_redirects=False,
    )
    assert created.status_code == 201, created.text

    listed = client.get(f"{BASE}/", headers=auth("alice"), follow_redirects=False)
    assert listed.status_code == 200, listed.text
    assert [s["name"] for s in listed.json()["data"]["items"]] == ["Trailing Slash Strategy"]


def test_strategy_version_persists_risk_config_guards_and_internal_signals_override(
    client: TestClient,
):
    risk_cfg = {"sl_mode": "pips", "sl_pips": 25.0, "tp_mode": "rr_multiple", "target_rr": 2.0}
    guards = {"session_start_utc": 7, "session_end_utc": 17, "max_spread_pips": 2.0}
    created = client.post(
        BASE,
        json={
            "name": "Guarded Trend",
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 5, "slow_period": 12, "atr_period": 4},
            "risk_config": risk_cfg,
            "execution_guards": guards,
        },
        headers=auth("alice"),
    )
    assert created.status_code == 201, created.text
    strat_id = created.json()["data"]["strategy"]["id"]
    v1 = created.json()["data"]["version"]
    assert v1["risk_config"] == risk_cfg
    assert v1["execution_guards"] == guards

    v2 = client.post(
        f"{BASE}/{strat_id}/versions",
        json={
            "params": {"fast_period": 4, "slow_period": 10, "atr_period": 4},
            "risk_config": {"sl_mode": "atr_multiple", "sl_atr_mult": 1.8},
            "execution_guards": {"max_spread_to_sl_ratio": 0.15},
        },
        headers=auth("alice"),
    )
    assert v2.status_code == 201, v2.text
    v2_data = v2.json()["data"]["version"]
    assert v2_data["risk_config"] == {"sl_mode": "atr_multiple", "sl_atr_mult": 1.8}
    assert v2_data["execution_guards"] == {"max_spread_to_sl_ratio": 0.15}

    resolved = client.get(
        f"{BASE}/internal/resolve",
        params={"user_id": "alice", "strategy_id": strat_id, "version_id": v1["id"]},
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert resolved.status_code == 200
    assert resolved.json()["data"]["version"]["risk_config"] == risk_cfg
    assert resolved.json()["data"]["version"]["execution_guards"] == guards

    t0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    closes = ["1.10500"] * 10 + ["1.10100", "1.09900", "1.10300", "1.10900"]
    bars = [
        {
            "time": (t0 + timedelta(minutes=15 * i)).isoformat().replace("+00:00", "Z"),
            "open": c,
            "high": str(float(c) + 0.0005),
            "low": str(float(c) - 0.0005),
            "close": c,
            "volume": 100,
        }
        for i, c in enumerate(closes)
    ]
    sigs = client.post(
        f"{BASE}/internal/signals",
        json={
            "user_id": "alice",
            "strategy_id": strat_id,
            "version_id": v1["id"],
            "bars": bars,
            "params_override": {"fast_period": 3, "slow_period": 6},
        },
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert sigs.status_code == 200, sigs.text
    assert any(s["desired_side"] == "BUY" for s in sigs.json()["data"]["signals"])

    bad_sigs = client.post(
        f"{BASE}/internal/signals",
        json={
            "user_id": "alice",
            "strategy_id": strat_id,
            "version_id": v1["id"],
            "bars": bars,
            "params_override": {"fast_period": 30, "slow_period": 10},
        },
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert bad_sigs.status_code == 400
    assert bad_sigs.json()["error"]["code"] == "INVALID_STRATEGY_PARAMS"
