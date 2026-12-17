import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pymongo.errors
import pytest
import pytest_asyncio

from mt5_bridge_service.adapters.outbound.mongo_accounts import MongoAccountRepository
from mt5_bridge_service.adapters.outbound.mongo_commands import MongoCommandRepository
from mt5_bridge_service.adapters.outbound.mongo_markets import MongoMarketRepository
from mt5_bridge_service.adapters.outbound.mongo_tokens import MongoTokenRepository
from mt5_bridge_service.adapters.outbound.system_clock import SystemClock
from mt5_bridge_service.adapters.outbound.uuid_ids import UuidIdGenerator
from mt5_bridge_service.domain.account import BrokerAccount, Heartbeat
from mt5_bridge_service.domain.command import (
    BrokerCommand,
    CommandAck,
    CommandAction,
    CommandStatus,
)
from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot
from mt5_bridge_service.domain.token import IngestToken, hash_token
from trading_shared.mongo import create_mongo_client

MONGO_URL = "mongodb://localhost:27017"
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def db():
    client = create_mongo_client(MONGO_URL)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    database = client[f"test_mt5_bridge_{uuid.uuid4().hex}"]
    try:
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


@pytest_asyncio.fixture
async def tokens(db):
    repo = MongoTokenRepository(db)
    await repo.create_indexes()
    return repo


@pytest_asyncio.fixture
async def accounts(db):
    repo = MongoAccountRepository(db)
    await repo.create_indexes()
    return repo


def _token(token_id: str = "t1", user_id: str = "u1", plaintext: str = "secret-1") -> IngestToken:
    return IngestToken(
        id=token_id,
        user_id=user_id,
        name="ea",
        hash=hash_token(plaintext),
        created_at=T0,
        last_used_at=None,
        revoked_at=None,
    )


def test_system_clock_and_ids():
    assert SystemClock().now().tzinfo is not None
    ids = UuidIdGenerator()
    assert ids.new_id() != ids.new_id()


async def test_token_roundtrip_and_hash_lookup(tokens, db):
    token = _token()
    await tokens.add(token)

    assert await tokens.get("u1", "t1") == token
    assert await tokens.get("u2", "t1") is None
    assert await tokens.find_active_by_hash(hash_token("secret-1")) == token
    assert await tokens.find_active_by_hash(hash_token("other")) is None
    stored = await db["ingest_tokens"].find_one({"_id": "t1"})
    assert "secret-1" not in str(stored)


async def test_token_hash_is_unique(tokens):
    await tokens.add(_token("t1"))
    with pytest.raises(pymongo.errors.DuplicateKeyError):
        await tokens.add(_token("t2"))


async def test_revoked_token_not_found_active(tokens):
    await tokens.add(_token())

    await tokens.mark_revoked("u2", "t1", T0)  # another user's revoke is a no-op
    assert await tokens.find_active_by_hash(hash_token("secret-1")) is not None

    await tokens.mark_revoked("u1", "t1", T0)
    await tokens.mark_revoked("u1", "t1", T0 + timedelta(hours=1))

    assert await tokens.find_active_by_hash(hash_token("secret-1")) is None
    assert (await tokens.get("u1", "t1")).revoked_at == T0


async def test_list_tokens_only_own_user_newest_first(tokens):
    await tokens.add(_token("old", plaintext="a"))
    await tokens.add(replace(_token("new", plaintext="b"), created_at=T0 + timedelta(minutes=1)))
    await tokens.add(_token("other", user_id="u2", plaintext="c"))

    assert [t.id for t in await tokens.list_for_user("u1")] == ["new", "old"]


async def test_touch_last_used_only_for_owner(tokens):
    await tokens.add(_token())
    await tokens.touch_last_used("u2", "t1", T0)
    assert (await tokens.get("u1", "t1")).last_used_at is None

    await tokens.touch_last_used("u1", "t1", T0 + timedelta(seconds=5))
    assert (await tokens.get("u1", "t1")).last_used_at == T0 + timedelta(seconds=5)


def _account(user_id: str = "u1", login: int = 123, balance: str = "1000.50", at=T0):
    hb = Heartbeat(
        login=login,
        server="Broker-Demo",
        balance=Decimal(balance),
        equity=Decimal("999.25"),
        terminal_build=4410,
    )
    return BrokerAccount.from_heartbeat(user_id, hb, at)


async def test_heartbeat_upserts_account_by_account_ref(accounts, db):
    first = await accounts.upsert_heartbeat(_account())
    await db["accounts"].update_one(
        {"account_ref": "123@Broker-Demo"}, {"$set": {"last_deal_at": T0}}
    )

    later = T0 + timedelta(minutes=1)
    second = await accounts.upsert_heartbeat(_account(balance="1100", at=later))

    assert first == _account()
    assert await db["accounts"].count_documents({}) == 1
    assert second.balance == Decimal("1100")
    assert second.equity == Decimal("999.25")
    assert second.last_heartbeat == later
    assert second.last_deal_at == T0
    assert second.terminal_build == 4410


async def test_list_accounts_only_returns_own_user(accounts):
    await accounts.upsert_heartbeat(_account("u1", 123))
    await accounts.upsert_heartbeat(_account("u2", 123))
    await accounts.upsert_heartbeat(_account("u1", 456))

    mine = await accounts.list_for_user("u1")

    assert [a.account_ref for a in mine] == ["123@Broker-Demo", "456@Broker-Demo"]
    assert {a.user_id for a in mine} == {"u1"}


async def test_account_key_is_unique_per_user(accounts, db):
    await accounts.upsert_heartbeat(_account())
    with pytest.raises(pymongo.errors.DuplicateKeyError):
        await db["accounts"].insert_one({"user_id": "u1", "account_ref": "123@Broker-Demo"})


async def test_touch_last_deal_only_raises_it_and_only_for_owner(accounts, db):
    await accounts.upsert_heartbeat(_account("u1"))
    await accounts.upsert_heartbeat(_account("u2"))
    newer = T0 + timedelta(hours=1)

    await accounts.touch_last_deal("u1", "123@Broker-Demo", newer)
    await accounts.touch_last_deal("u1", "123@Broker-Demo", T0 - timedelta(days=9))
    await accounts.touch_last_deal("u1", "999@Broker-Demo", newer)

    [mine] = await accounts.list_for_user("u1")
    [theirs] = await accounts.list_for_user("u2")
    assert mine.last_deal_at == newer
    assert theirs.last_deal_at is None
    assert await db["accounts"].count_documents({}) == 2

    await accounts.upsert_heartbeat(_account("u1", at=newer + timedelta(minutes=1)))
    [mine] = await accounts.list_for_user("u1")
    assert mine.last_deal_at == newer


async def test_mongo_market_and_command_repositories_roundtrip(db):
    markets = MongoMarketRepository(db)
    commands = MongoCommandRepository(db)
    await markets.create_indexes()
    await commands.create_indexes()

    candle = MarketCandle(
        user_id="u1",
        account_ref="123@Broker-Demo",
        symbol="EURUSD",
        timeframe="M15",
        time=T0,
        open=Decimal("1.1000"),
        high=Decimal("1.1020"),
        low=Decimal("1.0990"),
        close=Decimal("1.1015"),
        tick_volume=150,
        spread_points=10,
    )
    assert await markets.upsert_candles([candle, candle]) == 2
    assert len(await markets.list_candles("u1", symbol="EURUSD", timeframe="M15")) == 1
    assert await markets.list_candles("u2", symbol="EURUSD", timeframe="M15") == []

    candle_later = replace(candle, time=T0 + timedelta(minutes=15))
    candle_other = replace(candle, symbol="GBPUSD", timeframe="H1", time=T0 + timedelta(hours=1))
    candle_u2 = replace(candle, user_id="u2", symbol="USDJPY", timeframe="M5")
    await markets.upsert_candles([candle_later, candle_other, candle_u2])
    assert await markets.list_candle_symbols("u1") == [
        ("EURUSD", "M15", 2, T0, T0 + timedelta(minutes=15)),
        ("GBPUSD", "H1", 1, T0 + timedelta(hours=1), T0 + timedelta(hours=1)),
    ]
    assert await markets.list_candle_symbols("u2") == [
        ("USDJPY", "M5", 1, T0, T0),
    ]

    quote = QuoteSnapshot(
        user_id="u1",
        account_ref="123@Broker-Demo",
        symbol="EURUSD",
        bid=Decimal("1.1014"),
        ask=Decimal("1.1015"),
        spread_points=10,
        point=Decimal("0.00001"),
        contract_size=Decimal("100000"),
        volume_min=Decimal("0.01"),
        volume_step=Decimal("0.01"),
        volume_max=Decimal("100.00"),
        tick_time=T0,
        received_at=T0,
    )
    await markets.upsert_quotes([quote])
    assert len(await markets.list_quotes("u1")) == 1

    pos = OpenPositionSnapshot(
        user_id="u1",
        account_ref="123@Broker-Demo",
        ticket=777,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.20"),
        open_price=Decimal("1.1015"),
        sl=Decimal("1.0950"),
        tp=None,
        profit=Decimal("0.00"),
        magic=3001,
        comment="TB:cmd-1",
        opened_at=T0,
        updated_at=T0,
    )
    await markets.replace_open_positions("u1", "123@Broker-Demo", [pos])
    assert [p.ticket for p in await markets.list_positions("u1")] == [777]
    await markets.replace_open_positions("u1", "123@Broker-Demo", [])
    assert await markets.list_positions("u1") == []

    cmd = BrokerCommand.create(
        id="c1",
        user_id="u1",
        account_ref="123@Broker-Demo",
        command_id="cmd-1",
        deployment_id="dep-1",
        action=CommandAction.OPEN_MARKET,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        now=T0,
    )
    stored, created = await commands.enqueue_idempotent(cmd)
    assert created is True
    dup, created2 = await commands.enqueue_idempotent(replace(cmd, id="c-dup"))
    assert created2 is False
    assert dup.id == "c1"

    leased = await commands.lease_next("u1", "123@Broker-Demo", T0 + timedelta(seconds=1), 15)
    assert leased is not None and leased.status == CommandStatus.LEASED
    acked = await commands.ack_command(
        "u1",
        "c1",
        CommandAck(outcome="done", retcode=10009, deal_ticket=90, position_ticket=777),
        T0 + timedelta(seconds=2),
    )
    assert acked.status == CommandStatus.ACKED_DONE
    assert acked.position_ticket == 777

    # FETCH_CANDLES roundtrip and >= 120s lease duration
    fc_start = T0 - timedelta(days=30)
    fc_end = T0
    fc_cmd = BrokerCommand.create(
        id="c-fc",
        user_id="u1",
        account_ref="123@Broker-Demo",
        command_id="cmd-fc",
        deployment_id="backtester-sync",
        action=CommandAction.FETCH_CANDLES,
        symbol="EURUSD",
        timeframe="H1",
        start_time=fc_start,
        end_time=fc_end,
        ttl_seconds=300,
        now=T0,
    )
    stored_fc, created_fc = await commands.enqueue_idempotent(fc_cmd)
    assert created_fc is True
    assert stored_fc.timeframe == "H1"
    assert stored_fc.start_time == fc_start
    assert stored_fc.end_time == fc_end

    lease_at = T0 + timedelta(seconds=5)
    leased_fc = await commands.lease_next("u1", "123@Broker-Demo", lease_at, 15)
    assert leased_fc is not None
    assert leased_fc.action == CommandAction.FETCH_CANDLES
    assert leased_fc.timeframe == "H1"
    assert leased_fc.start_time == fc_start
    assert leased_fc.end_time == fc_end
    assert leased_fc.lease_expires_at == lease_at + timedelta(seconds=120)
