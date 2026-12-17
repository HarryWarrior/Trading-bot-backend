"""Broker execution command queue domain: lifecycle, hedging invariants, and MT5 retcodes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from mt5_bridge_service.domain.errors import InvalidCommand, InvalidCommandAck

DEFAULT_COMMAND_TTL_SECONDS = 60
MAX_COMMAND_TTL_SECONDS = 300
DEFAULT_LEASE_SECONDS = 15
FETCH_CANDLES_LEASE_SECONDS = 120
VALID_CANDLE_TIMEFRAMES = frozenset({"M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"})


class CommandAction(StrEnum):
    OPEN_MARKET = "OPEN_MARKET"
    CLOSE_POSITION = "CLOSE_POSITION"
    MODIFY_SL_TP = "MODIFY_SL_TP"
    FLATTEN_ALL = "FLATTEN_ALL"
    FETCH_CANDLES = "FETCH_CANDLES"


class CommandStatus(StrEnum):
    PENDING = "PENDING"
    LEASED = "LEASED"
    ACKED_DONE = "ACKED_DONE"
    ACKED_REJECTED = "ACKED_REJECTED"
    AMBIGUOUS_TIMEOUT = "AMBIGUOUS_TIMEOUT"
    EXPIRED = "EXPIRED"


TERMINAL_STATUSES = frozenset(
    {
        CommandStatus.ACKED_DONE,
        CommandStatus.ACKED_REJECTED,
        CommandStatus.AMBIGUOUS_TIMEOUT,
        CommandStatus.EXPIRED,
    }
)


class RetcodeClass(StrEnum):
    FILLED = "FILLED"
    AMBIGUOUS = "AMBIGUOUS"
    PRICE_MOVED = "PRICE_MOVED"
    TERMINAL_REJECT = "TERMINAL_REJECT"


_RETCODE_MAP: dict[int, RetcodeClass] = {
    10004: RetcodeClass.PRICE_MOVED,  # TRADE_RETCODE_REQUOTE
    10008: RetcodeClass.FILLED,  # TRADE_RETCODE_PLACED
    10009: RetcodeClass.FILLED,  # TRADE_RETCODE_DONE
    10010: RetcodeClass.FILLED,  # TRADE_RETCODE_DONE_PARTIAL
    10012: RetcodeClass.AMBIGUOUS,  # TRADE_RETCODE_TIMEOUT
    10020: RetcodeClass.PRICE_MOVED,  # TRADE_RETCODE_PRICE_CHANGED
    10021: RetcodeClass.PRICE_MOVED,  # TRADE_RETCODE_PRICE_OFF
    10025: RetcodeClass.FILLED,  # TRADE_RETCODE_NO_CHANGES
    10031: RetcodeClass.AMBIGUOUS,  # TRADE_RETCODE_CONNECTION
}


def classify_retcode(retcode: int) -> RetcodeClass:
    """Map an MT5 ``TRADE_RETCODE_*`` integer into fail-closed execution categories."""
    return _RETCODE_MAP.get(retcode, RetcodeClass.TERMINAL_REJECT)


def _require_aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


@dataclass(frozen=True)
class CommandAck:
    outcome: str
    retcode: int | None = None
    message: str = ""
    deal_ticket: int | None = None
    position_ticket: int | None = None
    fill_price: Decimal | None = None

    def __post_init__(self) -> None:
        if self.outcome not in ("done", "rejected", "ambiguous"):
            raise InvalidCommandAck(f"Unsupported command ack outcome: {self.outcome!r}")


@dataclass(frozen=True)
class BrokerCommand:
    """Single idempotent order command queued for a user's MT5 EA terminal."""

    id: str
    user_id: str
    account_ref: str
    command_id: str
    deployment_id: str
    action: CommandAction
    symbol: str
    side: str | None = None
    volume_lots: Decimal | None = None
    sl: Decimal | None = None
    tp: Decimal | None = None
    position_ticket: int | None = None
    magic: int = 3001
    comment: str = ""
    timeframe: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    status: CommandStatus = CommandStatus.PENDING
    retcode: int | None = None
    retcode_class: RetcodeClass | None = None
    message: str = ""
    deal_ticket: int | None = None
    fill_price: Decimal | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    lease_expires_at: datetime | None = None
    expires_at: datetime | None = None

    @classmethod
    def create(
        cls,
        *,
        id: str,
        user_id: str,
        account_ref: str,
        command_id: str,
        deployment_id: str,
        action: CommandAction,
        symbol: str,
        now: datetime,
        side: str | None = None,
        volume_lots: Decimal | None = None,
        sl: Decimal | None = None,
        tp: Decimal | None = None,
        position_ticket: int | None = None,
        magic: int = 3001,
        comment: str = "",
        timeframe: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        ttl_seconds: int = DEFAULT_COMMAND_TTL_SECONDS,
    ) -> BrokerCommand:
        _require_aware_utc(now, "now")
        clean_symbol = symbol.strip().upper()
        clean_timeframe = timeframe.strip().upper() if timeframe is not None else None
        if not command_id.strip():
            raise InvalidCommand("command_id is required")
        if not deployment_id.strip():
            raise InvalidCommand("deployment_id is required")
        if ttl_seconds <= 0 or ttl_seconds > MAX_COMMAND_TTL_SECONDS:
            raise InvalidCommand(f"ttl_seconds must be between 1 and {MAX_COMMAND_TTL_SECONDS}")
        if action != CommandAction.FLATTEN_ALL and not clean_symbol:
            raise InvalidCommand("symbol is required")
        if action == CommandAction.OPEN_MARKET:
            if side not in ("BUY", "SELL"):
                raise InvalidCommand("OPEN_MARKET requires side BUY or SELL")
            if volume_lots is None or volume_lots <= 0:
                raise InvalidCommand("OPEN_MARKET requires positive volume_lots")
        elif action == CommandAction.CLOSE_POSITION:
            if position_ticket is None or position_ticket <= 0:
                raise InvalidCommand("CLOSE_POSITION requires a positive position_ticket")
        elif action == CommandAction.MODIFY_SL_TP:
            if position_ticket is None or position_ticket <= 0:
                raise InvalidCommand("MODIFY_SL_TP requires a positive position_ticket")
            if sl is None and tp is None:
                raise InvalidCommand("MODIFY_SL_TP requires sl or tp")
        elif action == CommandAction.FETCH_CANDLES:
            if clean_timeframe not in VALID_CANDLE_TIMEFRAMES:
                raise InvalidCommand(
                    f"FETCH_CANDLES requires a valid timeframe ({', '.join(sorted(VALID_CANDLE_TIMEFRAMES))})"
                )
            if start_time is None or end_time is None:
                raise InvalidCommand("FETCH_CANDLES requires start_time and end_time")
            if start_time.tzinfo is None or start_time.utcoffset() != timedelta(0):
                raise InvalidCommand("FETCH_CANDLES start_time must be timezone-aware UTC")
            if end_time.tzinfo is None or end_time.utcoffset() != timedelta(0):
                raise InvalidCommand("FETCH_CANDLES end_time must be timezone-aware UTC")
            if start_time >= end_time:
                raise InvalidCommand("FETCH_CANDLES requires start_time < end_time")

        return cls(
            id=id,
            user_id=user_id,
            account_ref=account_ref.strip(),
            command_id=command_id.strip(),
            deployment_id=deployment_id.strip(),
            action=action,
            symbol=clean_symbol,
            side=side,
            volume_lots=volume_lots,
            sl=sl,
            tp=tp,
            position_ticket=position_ticket,
            magic=magic,
            comment=comment[:31],
            timeframe=clean_timeframe,
            start_time=start_time,
            end_time=end_time,
            status=CommandStatus.PENDING,
            created_at=now,
            updated_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )

    def lease(self, at: datetime, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> BrokerCommand:
        _require_aware_utc(at, "at")
        if lease_seconds <= 0:
            raise InvalidCommand("lease_seconds must be positive")
        if self.status in TERMINAL_STATUSES:
            raise InvalidCommand(f"Cannot lease command in terminal status {self.status}")
        if self.expires_at is not None and at >= self.expires_at:
            raise InvalidCommand("Cannot lease an expired command")
        if (
            self.status == CommandStatus.LEASED
            and self.lease_expires_at is not None
            and at < self.lease_expires_at
        ):
            raise InvalidCommand("Command is currently leased")
        return replace(
            self,
            status=CommandStatus.LEASED,
            lease_expires_at=at + timedelta(seconds=lease_seconds),
            updated_at=at,
        )

    def expire(self, at: datetime) -> BrokerCommand:
        _require_aware_utc(at, "at")
        if self.status in TERMINAL_STATUSES:
            return self
        return replace(self, status=CommandStatus.EXPIRED, updated_at=at)

    def apply_ack(self, ack: CommandAck, at: datetime) -> BrokerCommand:
        _require_aware_utc(at, "at")
        if self.status in TERMINAL_STATUSES:
            raise InvalidCommandAck(f"Command already finalized with status {self.status}")

        retcode_class = (
            classify_retcode(ack.retcode) if ack.retcode is not None and ack.retcode != 0 else None
        )
        if ack.outcome == "ambiguous" or retcode_class == RetcodeClass.AMBIGUOUS:
            next_status = CommandStatus.AMBIGUOUS_TIMEOUT
        elif ack.outcome == "done" and retcode_class in (None, RetcodeClass.FILLED):
            next_status = CommandStatus.ACKED_DONE
        else:
            next_status = CommandStatus.ACKED_REJECTED

        return replace(
            self,
            status=next_status,
            retcode=ack.retcode,
            retcode_class=retcode_class,
            message=ack.message,
            deal_ticket=ack.deal_ticket,
            position_ticket=(
                ack.position_ticket if ack.position_ticket is not None else self.position_ticket
            ),
            fill_price=ack.fill_price,
            updated_at=at,
        )
