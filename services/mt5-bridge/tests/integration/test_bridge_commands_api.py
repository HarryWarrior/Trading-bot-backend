"""Integration tests for mt5-bridge market ingest, open positions, and command queue APIs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import jwt
import pytest
from fastapi.testclient import TestClient

from mt5_bridge_service.main import create_app
from mt5_bridge_service.settings import BridgeSettings

SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-ingest-service-key-with-enough-length-0123456789"
BASE = "/api/v1/mt5-bridge"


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


def bearer(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


def service_headers() -> dict[str, str]:
    return {"X-Service-Key": SERVICE_KEY}


@pytest.fixture
def client(tokens, accounts, journal, clock, markets, commands, ids) -> TestClient:
    settings = BridgeSettings(
        _env_file=None,
        environment="test",
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
    )
    app = create_app(
        settings,
        journal=journal,
        tokens=tokens,
        accounts=accounts,
        clock=clock,
        markets=markets,
        commands=commands,
        ids=ids,
    )
    return TestClient(app)


def _issue(client: TestClient, user_id: str = "alice") -> str:
    res = client.post(f"{BASE}/tokens", json={"name": f"EA-{user_id}"}, headers=auth(user_id))
    assert res.status_code == 201
    return res.json()["data"]["plaintext_token"]


def test_heartbeat_returns_adaptive_poll_interval_and_mode_metadata(client):
    token = _issue(client, "alice")
    res = client.post(
        f"{BASE}/ingest/heartbeat",
        json={
            "account_login": 5039281,
            "server": "MetaQuotes-Demo",
            "balance": "5000.00",
            "equity": "5000.00",
            "terminal_build": 4755,
            "trade_mode": "demo",
            "margin_mode": "hedging",
            "broker_timezone": "America/New_York+7",
        },
        headers=bearer(token),
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["command_poll_interval_seconds"] == 60
    assert data["account"]["trade_mode"] == "demo"
    assert data["account"]["margin_mode"] == "hedging"
    assert data["account"]["broker_timezone"] == "America/New_York+7"

    # Arm live mode via service key -> next heartbeat drops interval to 2 s
    arm = client.post(
        f"{BASE}/internal/accounts/5039281@MetaQuotes-Demo/arm",
        params={"user_id": "alice"},
        json={"armed": True},
        headers=service_headers(),
    )
    assert arm.status_code == 200
    assert arm.json()["data"]["command_poll_interval_seconds"] == 2

    beat2 = client.post(
        f"{BASE}/ingest/heartbeat",
        json={
            "account_login": 5039281,
            "server": "MetaQuotes-Demo",
            "balance": "5000.00",
            "equity": "5000.00",
            "terminal_build": 4755,
            "trade_mode": "demo",
            "margin_mode": "hedging",
            "broker_timezone": "America/New_York+7",
        },
        headers=bearer(token),
    )
    assert beat2.json()["data"]["command_poll_interval_seconds"] == 2


def test_market_candles_with_dst_server_time_and_positions_sync(client):
    token = _issue(client, "alice")
    bob_token = _issue(client, "bob")

    # Configure broker timezone via heartbeat
    client.post(
        f"{BASE}/ingest/heartbeat",
        json={
            "account_login": 1001,
            "server": "FTMO-Demo",
            "balance": "5000.00",
            "equity": "5000.00",
            "trade_mode": "demo",
            "margin_mode": "hedging",
            "broker_timezone": "America/New_York+7",
        },
        headers=bearer(token),
    )

    # Naive server time in US winter -> 12:00 GMT+2 = 10:00Z
    res = client.post(
        f"{BASE}/ingest/market",
        json={
            "account_login": 1001,
            "server": "FTMO-Demo",
            "candles": [
                {
                    "symbol": "EURUSD",
                    "timeframe": "M15",
                    "time": "2026-01-15T12:00:00",
                    "open": "1.1000",
                    "high": "1.1010",
                    "low": "1.0990",
                    "close": "1.1005",
                    "tick_volume": 200,
                    "spread_points": 10,
                }
            ],
            "quotes": [
                {
                    "symbol": "EURUSD",
                    "bid": "1.1005",
                    "ask": "1.1006",
                    "spread_points": 10,
                    "point": "0.00001",
                    "contract_size": "100000",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "tick_time": "2026-01-15T10:01:00Z",
                }
            ],
        },
        headers=bearer(token),
    )
    assert res.status_code == 200
    assert res.json()["data"] == {"candles_upserted": 1, "quotes_upserted": 1}

    candles = client.get(
        f"{BASE}/candles",
        params={"symbol": "EURUSD", "timeframe": "M15"},
        headers=auth("alice"),
    )
    assert candles.status_code == 200
    assert candles.json()["data"]["items"][0]["time"] == "2026-01-15T10:00:00Z"

    # Multi-tenant isolation
    assert client.get(f"{BASE}/candles", headers=auth("bob")).json()["data"]["items"] == []
    assert client.get(f"{BASE}/quotes", headers=auth("bob")).json()["data"]["items"] == []

    # Open positions snapshot sync & replacement
    p1 = client.post(
        f"{BASE}/ingest/positions",
        json={
            "account_login": 1001,
            "server": "FTMO-Demo",
            "positions": [
                {
                    "ticket": 4242,
                    "symbol": "EURUSD",
                    "side": "BUY",
                    "volume_lots": "0.10",
                    "open_price": "1.1005",
                    "sl": "1.0950",
                    "tp": "1.1100",
                    "profit": "5.25",
                    "magic": 3001,
                    "comment": "TB:c1",
                    "opened_at": "2026-01-15T10:01:00Z",
                }
            ],
        },
        headers=bearer(token),
    )
    assert p1.status_code == 200
    assert (
        client.get(f"{BASE}/positions", headers=auth("alice")).json()["data"]["items"][0]["ticket"]
        == 4242
    )

    # Bob's empty positions call never deletes Alice's positions
    client.post(
        f"{BASE}/ingest/positions",
        json={"account_login": 1001, "server": "FTMO-Demo", "positions": []},
        headers=bearer(bob_token),
    )
    assert (
        len(
            client.get(
                f"{BASE}/internal/accounts/1001@FTMO-Demo/positions",
                params={"user_id": "alice"},
                headers=service_headers(),
            ).json()["data"]["items"]
        )
        == 1
    )


def test_command_queue_enqueue_idempotency_lease_and_ack(client, clock):
    token = _issue(client, "alice")
    bob_token = _issue(client, "bob")

    # Service key required to enqueue
    unauth = client.post(
        f"{BASE}/commands",
        json={
            "user_id": "alice",
            "account_ref": "555@Demo",
            "command_id": "cmd-1",
            "deployment_id": "dep-1",
            "action": "OPEN_MARKET",
            "symbol": "EURUSD",
            "side": "BUY",
            "volume_lots": "0.10",
        },
    )
    assert unauth.status_code == 403

    payload = {
        "user_id": "alice",
        "account_ref": "555@Demo",
        "command_id": "cmd-1",
        "deployment_id": "dep-1",
        "action": "OPEN_MARKET",
        "symbol": "EURUSD",
        "side": "BUY",
        "volume_lots": "0.10",
        "sl": "1.0950",
        "tp": "1.1100",
    }
    q1 = client.post(f"{BASE}/commands", json=payload, headers=service_headers())
    assert q1.status_code == 201
    assert q1.json()["data"]["created"] is True
    cmd_id = q1.json()["data"]["command"]["id"]

    # Replay same command_id -> idempotent 200, created=False
    q2 = client.post(f"{BASE}/commands", json=payload, headers=service_headers())
    assert q2.status_code == 200
    assert q2.json()["data"]["created"] is False
    assert q2.json()["data"]["command"]["id"] == cmd_id

    # Bob's EA cannot see Alice's command
    bob_next = client.get(
        f"{BASE}/commands/next",
        params={"account_login": 555, "server": "Demo"},
        headers=bearer(bob_token),
    )
    assert bob_next.status_code == 200
    assert bob_next.json()["data"]["command"] is None

    # Alice's EA leases it cleanly
    nxt = client.get(
        f"{BASE}/commands/next",
        params={"account_login": 555, "server": "Demo"},
        headers=bearer(token),
    )
    assert nxt.status_code == 200
    leased = nxt.json()["data"]["command"]
    assert leased["id"] == cmd_id
    assert leased["status"] == "LEASED"
    assert leased["volume_lots"] == float(Decimal("0.10"))

    # Immediate second poll while lease active returns None
    nxt2 = client.get(
        f"{BASE}/commands/next",
        params={"account_login": 555, "server": "Demo"},
        headers=bearer(token),
    )
    assert nxt2.json()["data"]["command"] is None

    # Ack fill
    ack = client.post(
        f"{BASE}/commands/{cmd_id}/ack",
        json={
            "outcome": "done",
            "retcode": 10009,
            "message": "TRADE_RETCODE_DONE",
            "deal_ticket": 7001,
            "position_ticket": 9001,
            "fill_price": "1.1002",
        },
        headers=bearer(token),
    )
    assert ack.status_code == 200
    acked_cmd = ack.json()["data"]["command"]
    assert acked_cmd["status"] == "ACKED_DONE"
    assert acked_cmd["position_ticket"] == 9001

    # Bob cannot inspect Alice's commands
    assert client.get(f"{BASE}/commands", headers=auth("bob")).json()["data"]["items"] == []
    assert len(client.get(f"{BASE}/commands", headers=auth("alice")).json()["data"]["items"]) == 1


def test_internal_market_symbols_requires_service_key_and_scopes_by_user(client, markets):
    import asyncio

    from mt5_bridge_service.domain.market import MarketCandle

    t0 = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    t1 = datetime(2026, 2, 1, 10, 15, tzinfo=UTC)
    asyncio.run(
        markets.upsert_candles(
            [
                MarketCandle(
                    user_id="alice",
                    account_ref="1001@Demo",
                    symbol="GBPUSD",
                    timeframe="H1",
                    time=t0,
                    open=Decimal("1.2500"),
                    high=Decimal("1.2510"),
                    low=Decimal("1.2490"),
                    close=Decimal("1.2505"),
                    tick_volume=100,
                ),
                MarketCandle(
                    user_id="alice",
                    account_ref="1001@Demo",
                    symbol="EURUSD",
                    timeframe="M15",
                    time=t1,
                    open=Decimal("1.1010"),
                    high=Decimal("1.1020"),
                    low=Decimal("1.1000"),
                    close=Decimal("1.1015"),
                    tick_volume=120,
                ),
                MarketCandle(
                    user_id="alice",
                    account_ref="1001@Demo",
                    symbol="EURUSD",
                    timeframe="M15",
                    time=t0,
                    open=Decimal("1.1000"),
                    high=Decimal("1.1010"),
                    low=Decimal("1.0990"),
                    close=Decimal("1.1005"),
                    tick_volume=110,
                ),
                MarketCandle(
                    user_id="bob",
                    account_ref="2002@Demo",
                    symbol="USDJPY",
                    timeframe="M5",
                    time=t0,
                    open=Decimal("150.00"),
                    high=Decimal("150.10"),
                    low=Decimal("149.90"),
                    close=Decimal("150.05"),
                    tick_volume=90,
                ),
            ]
        )
    )

    assert (
        client.get(f"{BASE}/internal/market/symbols", params={"user_id": "alice"}).status_code
        == 403
    )
    assert (
        client.get(
            f"{BASE}/internal/market/symbols",
            params={"user_id": "alice"},
            headers={"X-Service-Key": "wrong-key"},
        ).status_code
        == 403
    )

    alice_res = client.get(
        f"{BASE}/internal/market/symbols",
        params={"user_id": "alice"},
        headers=service_headers(),
    )
    assert alice_res.status_code == 200
    assert alice_res.json()["data"]["items"] == [
        {
            "symbol": "EURUSD",
            "timeframe": "M15",
            "count": 2,
            "first_time": "2026-02-01T10:00:00Z",
            "last_time": "2026-02-01T10:15:00Z",
        },
        {
            "symbol": "GBPUSD",
            "timeframe": "H1",
            "count": 1,
            "first_time": "2026-02-01T10:00:00Z",
            "last_time": "2026-02-01T10:00:00Z",
        },
    ]

    bob_res = client.get(
        f"{BASE}/internal/market/symbols",
        params={"user_id": "bob"},
        headers=service_headers(),
    )
    assert bob_res.status_code == 200
    assert bob_res.json()["data"]["items"] == [
        {
            "symbol": "USDJPY",
            "timeframe": "M5",
            "count": 1,
            "first_time": "2026-02-01T10:00:00Z",
            "last_time": "2026-02-01T10:00:00Z",
        }
    ]

    charlie_res = client.get(
        f"{BASE}/internal/market/symbols",
        params={"user_id": "charlie"},
        headers=service_headers(),
    )
    assert charlie_res.status_code == 200
    assert charlie_res.json()["data"]["items"] == []


def test_internal_market_candles_supports_limit_up_to_50000(client, markets):
    import asyncio

    from mt5_bridge_service.domain.market import MarketCandle

    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    bulk = [
        MarketCandle(
            user_id="alice",
            account_ref="1001@Demo",
            symbol="EURUSD",
            timeframe="M1",
            time=t0 + timedelta(minutes=i),
            open=Decimal("1.1000"),
            high=Decimal("1.1010"),
            low=Decimal("1.0990"),
            close=Decimal("1.1005"),
            tick_volume=10,
        )
        for i in range(5005)
    ]
    asyncio.run(markets.upsert_candles(bulk))

    res = client.get(
        f"{BASE}/internal/market/candles",
        params={"user_id": "alice", "symbol": "EURUSD", "timeframe": "M1", "limit": 50000},
        headers=service_headers(),
    )
    assert res.status_code == 200
    assert len(res.json()["data"]["items"]) == 5005


def test_fetch_candles_command_and_internal_account_command_endpoints(client, clock):
    token = _issue(client, "alice")
    bob_token = _issue(client, "bob")

    # Register heartbeat for account with space in server name
    hb = client.post(
        f"{BASE}/ingest/heartbeat",
        json={
            "account_login": 778899,
            "server": "XMGlobal-MT5 2",
            "balance": "2500.00",
            "equity": "2500.00",
            "trade_mode": "demo",
            "margin_mode": "hedging",
        },
        headers=bearer(token),
    )
    assert hb.status_code == 200
    assert hb.json()["data"]["command_poll_interval_seconds"] == 60

    # Internal accounts requires service key and scopes by user_id
    assert client.get(f"{BASE}/internal/accounts", params={"user_id": "alice"}).status_code == 403
    accts_res = client.get(
        f"{BASE}/internal/accounts",
        params={"user_id": "alice"},
        headers=service_headers(),
    )
    assert accts_res.status_code == 200
    items = accts_res.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["account_ref"] == "778899@XMGlobal-MT5 2"
    assert items[0]["status"] == "connected"
    assert items[0]["trade_mode"] == "demo"
    assert items[0]["margin_mode"] == "hedging"
    assert items[0]["last_heartbeat"] is not None
    assert (
        client.get(
            f"{BASE}/internal/accounts",
            params={"user_id": "bob"},
            headers=service_headers(),
        ).json()["data"]["items"]
        == []
    )

    # Enqueue FETCH_CANDLES command with ttl_seconds=300
    bad_ttl = client.post(
        f"{BASE}/commands",
        json={
            "user_id": "alice",
            "account_ref": "778899@XMGlobal-MT5 2",
            "command_id": "fc-bad-ttl",
            "deployment_id": "backtester-sync",
            "action": "FETCH_CANDLES",
            "symbol": "EURUSD",
            "timeframe": "M15",
            "start_time": "2025-12-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:00Z",
            "ttl_seconds": 301,
        },
        headers=service_headers(),
    )
    assert bad_ttl.status_code == 422

    enq = client.post(
        f"{BASE}/commands",
        json={
            "user_id": "alice",
            "account_ref": "778899@XMGlobal-MT5 2",
            "command_id": "fc-1",
            "deployment_id": "backtester-sync",
            "action": "FETCH_CANDLES",
            "symbol": "EURUSD",
            "timeframe": "M15",
            "start_time": "2025-12-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:00Z",
            "ttl_seconds": 300,
        },
        headers=service_headers(),
    )
    assert enq.status_code == 201
    cmd_out = enq.json()["data"]["command"]
    cmd_id = cmd_out["id"]
    assert cmd_out["action"] == "FETCH_CANDLES"
    assert cmd_out["timeframe"] == "M15"
    assert cmd_out["start_time"] == "2025-12-01T00:00:00Z"
    assert cmd_out["end_time"] == "2026-01-01T00:00:00Z"

    # Heartbeat reports 2s poll interval while command is pending
    hb2 = client.post(
        f"{BASE}/ingest/heartbeat",
        json={
            "account_login": 778899,
            "server": "XMGlobal-MT5 2",
            "balance": "2500.00",
            "equity": "2500.00",
        },
        headers=bearer(token),
    )
    assert hb2.json()["data"]["command_poll_interval_seconds"] == 2

    # Bob cannot read Alice's command via internal endpoint
    assert (
        client.get(
            f"{BASE}/internal/commands/{cmd_id}",
            params={"user_id": "bob"},
            headers=service_headers(),
        ).status_code
        == 404
    )
    assert (
        client.get(f"{BASE}/internal/commands/{cmd_id}", params={"user_id": "alice"}).status_code
        == 403
    )

    # EA leases via GET /commands/next with spaces in server
    nxt = client.get(
        f"{BASE}/commands/next",
        params={"account_login": 778899, "server": "XMGlobal-MT5 2"},
        headers=bearer(token),
    )
    assert nxt.status_code == 200
    leased = nxt.json()["data"]["command"]
    assert leased["id"] == cmd_id
    assert leased["status"] == "LEASED"
    assert leased["timeframe"] == "M15"
    assert leased["start_time"] == "2025-12-01T00:00:00Z"
    assert leased["end_time"] == "2026-01-01T00:00:00Z"
    # FETCH_CANDLES lease must be >= 120s
    lease_exp = datetime.fromisoformat(leased["lease_expires_at"].replace("Z", "+00:00"))
    assert lease_exp >= clock.now() + timedelta(seconds=120)

    # Bob's EA never sees Alice's command
    assert (
        client.get(
            f"{BASE}/commands/next",
            params={"account_login": 778899, "server": "XMGlobal-MT5 2"},
            headers=bearer(bob_token),
        ).json()["data"]["command"]
        is None
    )

    # EA acks completion
    ack = client.post(
        f"{BASE}/commands/{cmd_id}/ack",
        json={"outcome": "done", "retcode": 0, "message": "Uploaded 420 candles"},
        headers=bearer(token),
    )
    assert ack.status_code == 200
    assert ack.json()["data"]["command"]["status"] == "ACKED_DONE"

    # Internal command lookup returns updated status and message
    get_cmd = client.get(
        f"{BASE}/internal/commands/{cmd_id}",
        params={"user_id": "alice"},
        headers=service_headers(),
    )
    assert get_cmd.status_code == 200
    fetched_cmd = get_cmd.json()["data"]["command"]
    assert fetched_cmd["status"] == "ACKED_DONE"
    assert fetched_cmd["message"] == "Uploaded 420 candles"
