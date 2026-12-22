"""Shared in-memory fakes for the mt5-bridge ports."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mt5_bridge_service.application.ports.journal import IngestDealsResult
from mt5_bridge_service.domain.account import BrokerAccount
from mt5_bridge_service.domain.command import (
    FETCH_CANDLES_LEASE_SECONDS,
    BrokerCommand,
    CommandAck,
    CommandAction,
    CommandStatus,
)
from mt5_bridge_service.domain.deal import RawDeal
from mt5_bridge_service.domain.errors import CommandNotFound
from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot
from mt5_bridge_service.domain.token import IngestToken


class FixedClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


class SequentialIds:
    def __init__(self) -> None:
        self.counter = 0

    def new_id(self) -> str:
        self.counter += 1
        return f"id-{self.counter}"


class FakeTokenRepository:
    def __init__(self) -> None:
        self.rows: dict[str, IngestToken] = {}

    async def add(self, token: IngestToken) -> None:
        self.rows[token.id] = token

    async def get(self, user_id: str, token_id: str) -> IngestToken | None:
        token = self.rows.get(token_id)
        return token if token is not None and token.user_id == user_id else None

    async def list_for_user(self, user_id: str) -> list[IngestToken]:
        mine = [t for t in self.rows.values() if t.user_id == user_id]
        return sorted(mine, key=lambda t: (t.created_at, t.id), reverse=True)

    async def mark_revoked(self, user_id: str, token_id: str, at: datetime) -> None:
        token = await self.get(user_id, token_id)
        if token is not None and token.revoked_at is None:
            self.rows[token_id] = replace(token, revoked_at=at)

    async def find_active_by_hash(self, token_hash: str) -> IngestToken | None:
        return next((t for t in self.rows.values() if t.hash == token_hash and t.is_active), None)

    async def touch_last_used(self, user_id: str, token_id: str, at: datetime) -> None:
        token = await self.get(user_id, token_id)
        if token is not None:
            self.rows[token_id] = replace(token, last_used_at=at)


class FakeAccountRepository:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], BrokerAccount] = {}

    async def upsert_heartbeat(self, account: BrokerAccount) -> BrokerAccount:
        key = (account.user_id, account.account_ref)
        existing = self.rows.get(key)
        stored = (
            account
            if existing is None
            else replace(
                account,
                last_deal_at=existing.last_deal_at,
                live_armed=existing.live_armed,
            )
        )
        self.rows[key] = stored
        return stored

    async def get_account(self, user_id: str, account_ref: str) -> BrokerAccount | None:
        return self.rows.get((user_id, account_ref))

    async def list_for_user(self, user_id: str) -> list[BrokerAccount]:
        mine = [a for a in self.rows.values() if a.user_id == user_id]
        return sorted(mine, key=lambda a: a.account_ref)

    async def touch_last_deal(self, user_id: str, account_ref: str, at: datetime) -> None:
        existing = self.rows.get((user_id, account_ref))
        if existing is None:
            return
        if existing.last_deal_at is None or at > existing.last_deal_at:
            self.rows[(user_id, account_ref)] = replace(existing, last_deal_at=at)

    async def set_live_armed(
        self, user_id: str, account_ref: str, armed: bool
    ) -> BrokerAccount | None:
        existing = self.rows.get((user_id, account_ref))
        if existing is None:
            return None
        updated = replace(existing, live_armed=armed)
        self.rows[(user_id, account_ref)] = updated
        return updated


class FakeMarketRepository:
    def __init__(self) -> None:
        self.candles: dict[tuple[str, str, str, str, datetime], MarketCandle] = {}
        self.quotes: dict[tuple[str, str, str], QuoteSnapshot] = {}
        self.positions: dict[tuple[str, str], list[OpenPositionSnapshot]] = {}

    async def upsert_candles(self, candles: list[MarketCandle]) -> int:
        for candle in candles:
            key = (
                candle.user_id,
                candle.account_ref,
                candle.symbol,
                candle.timeframe,
                candle.time,
            )
            self.candles[key] = candle
        return len(candles)

    async def upsert_quotes(self, quotes: list[QuoteSnapshot]) -> int:
        for quote in quotes:
            self.quotes[(quote.user_id, quote.account_ref, quote.symbol)] = quote
        return len(quotes)

    async def replace_open_positions(
        self, user_id: str, account_ref: str, positions: list[OpenPositionSnapshot]
    ) -> None:
        self.positions[(user_id, account_ref)] = sorted(positions, key=lambda p: p.ticket)

    async def list_candles(
        self,
        user_id: str,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        account_ref: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 500,
    ) -> list[MarketCandle]:
        items = [c for c in self.candles.values() if c.user_id == user_id]
        if symbol is not None:
            items = [c for c in items if c.symbol == symbol]
        if timeframe is not None:
            items = [c for c in items if c.timeframe == timeframe]
        if account_ref is not None:
            items = [c for c in items if c.account_ref == account_ref]
        if start is not None:
            items = [c for c in items if c.time >= start]
        if end is not None:
            items = [c for c in items if c.time <= end]
        items.sort(key=lambda c: c.time)
        return items[:limit]

    async def list_candle_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        grouped: dict[tuple[str, str], list[datetime]] = {}
        for c in self.candles.values():
            if c.user_id == user_id:
                grouped.setdefault((c.symbol, c.timeframe), []).append(c.time)
        return [
            (sym, tf, len(times), min(times), max(times))
            for (sym, tf), times in sorted(grouped.items())
        ]

    async def list_quotes(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        symbol: str | None = None,
    ) -> list[QuoteSnapshot]:
        items = [q for q in self.quotes.values() if q.user_id == user_id]
        if account_ref is not None:
            items = [q for q in items if q.account_ref == account_ref]
        if symbol is not None:
            items = [q for q in items if q.symbol == symbol]
        items.sort(key=lambda q: q.symbol)
        return items

    async def list_positions(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        magic: int | None = None,
    ) -> list[OpenPositionSnapshot]:
        out: list[OpenPositionSnapshot] = []
        for (uid, ref), pos_list in self.positions.items():
            if uid != user_id:
                continue
            if account_ref is not None and ref != account_ref:
                continue
            for p in pos_list:
                if magic is not None and p.magic != magic:
                    continue
                out.append(p)
        out.sort(key=lambda p: p.ticket)
        return out


class FakeCommandRepository:
    def __init__(self) -> None:
        self.rows: dict[str, BrokerCommand] = {}

    async def enqueue_idempotent(self, command: BrokerCommand) -> tuple[BrokerCommand, bool]:
        for existing in self.rows.values():
            if existing.user_id == command.user_id and existing.command_id == command.command_id:
                return existing, False
        self.rows[command.id] = command
        return command, True

    async def get(self, user_id: str, command_ref: str) -> BrokerCommand | None:
        for cmd in self.rows.values():
            if cmd.user_id == user_id and (cmd.id == command_ref or cmd.command_id == command_ref):
                return cmd
        return None

    async def list_for_user(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        deployment_id: str | None = None,
        status: CommandStatus | None = None,
        limit: int = 100,
    ) -> list[BrokerCommand]:
        items = [c for c in self.rows.values() if c.user_id == user_id]
        if account_ref is not None:
            items = [c for c in items if c.account_ref == account_ref]
        if deployment_id is not None:
            items = [c for c in items if c.deployment_id == deployment_id]
        if status is not None:
            items = [c for c in items if c.status == status]
        items.sort(key=lambda c: c.created_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        return items[:limit]

    async def lease_next(
        self,
        user_id: str,
        account_ref: str,
        now: datetime,
        lease_seconds: int,
    ) -> BrokerCommand | None:
        for key, cmd in list(self.rows.items()):
            if (
                cmd.user_id == user_id
                and cmd.account_ref == account_ref
                and cmd.status in (CommandStatus.PENDING, CommandStatus.LEASED)
                and cmd.expires_at is not None
                and cmd.expires_at <= now
            ):
                self.rows[key] = cmd.expire(now)

        candidates = [
            cmd
            for cmd in self.rows.values()
            if cmd.user_id == user_id
            and cmd.account_ref == account_ref
            and (
                cmd.status == CommandStatus.PENDING
                or (
                    cmd.status == CommandStatus.LEASED
                    and cmd.lease_expires_at is not None
                    and cmd.lease_expires_at <= now
                )
            )
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda c: c.created_at or now)
        candidate = candidates[0]
        effective_lease = (
            max(lease_seconds, FETCH_CANDLES_LEASE_SECONDS)
            if candidate.action == CommandAction.FETCH_CANDLES
            else lease_seconds
        )
        leased = candidate.lease(now, effective_lease)
        self.rows[leased.id] = leased
        return leased

    async def ack_command(
        self,
        user_id: str,
        command_ref: str,
        ack: CommandAck,
        now: datetime,
    ) -> BrokerCommand:
        cmd = await self.get(user_id, command_ref)
        if cmd is None:
            raise CommandNotFound(command_ref)
        acked = cmd.apply_ack(ack, now)
        self.rows[acked.id] = acked
        return acked

    async def has_active_commands(self, user_id: str, account_ref: str, now: datetime) -> bool:
        return any(
            c.user_id == user_id
            and c.account_ref == account_ref
            and c.status in (CommandStatus.PENDING, CommandStatus.LEASED)
            and (c.expires_at is None or c.expires_at > now)
            for c in self.rows.values()
        )


class FakeJournalGateway:
    """Records every forwarded batch; set ``error`` to make the next calls raise it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[RawDeal]]] = []
        self.error: Exception | None = None
        self.result: IngestDealsResult | None = None

    async def ingest_deals(
        self, user_id: str, account_ref: str, deals: list[RawDeal]
    ) -> IngestDealsResult:
        if self.error is not None:
            raise self.error
        self.calls.append((user_id, account_ref, list(deals)))
        if self.result is not None:
            return self.result
        return IngestDealsResult(received=len(deals), new=len(deals), trades_upserted=1)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def ids() -> SequentialIds:
    return SequentialIds()


@pytest.fixture
def tokens() -> FakeTokenRepository:
    return FakeTokenRepository()


@pytest.fixture
def accounts() -> FakeAccountRepository:
    return FakeAccountRepository()


@pytest.fixture
def journal() -> FakeJournalGateway:
    return FakeJournalGateway()


@pytest.fixture
def markets() -> FakeMarketRepository:
    return FakeMarketRepository()


@pytest.fixture
def commands() -> FakeCommandRepository:
    return FakeCommandRepository()
