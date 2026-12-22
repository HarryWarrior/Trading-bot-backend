"""Broker accounts seen through the EA heartbeat. There is deliberately no password field."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from mt5_bridge_service.domain.errors import InvalidHeartbeat
from mt5_bridge_service.domain.time import ZoneConverter

# The EA beats every 60 s; five missed beats mean the terminal (or the EA) is gone.
HEARTBEAT_TIMEOUT = timedelta(minutes=5)
VALID_TRADE_MODES = frozenset({"demo", "contest", "real"})
VALID_MARGIN_MODES = frozenset({"hedging", "netting"})


class AccountStatus(StrEnum):
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"


def account_ref(login: int, server: str) -> str:
    """Identity of an MT5 account, identical to the one journal and the mt5 service use."""
    return f"{login}@{server}"


@dataclass(frozen=True)
class Heartbeat:
    """What the EA reports periodically (60 s idle, 2 s when live-armed)."""

    login: int
    server: str
    balance: Decimal
    equity: Decimal
    terminal_build: int | None = None
    trade_mode: str | None = None
    margin_mode: str | None = None
    broker_timezone: str | None = None
    order_execution_enabled: bool = True
    allow_real_execution: bool = False


@dataclass(frozen=True)
class BrokerAccount:
    user_id: str
    account_ref: str
    login: int
    server: str
    balance: Decimal
    equity: Decimal
    last_heartbeat: datetime | None
    last_deal_at: datetime | None
    terminal_build: int | None = None
    trade_mode: str | None = None
    margin_mode: str | None = None
    broker_timezone: str | None = None
    live_armed: bool = False
    order_execution_enabled: bool = True
    allow_real_execution: bool = False

    def __post_init__(self) -> None:
        for name in ("last_heartbeat", "last_deal_at"):
            value = getattr(self, name)
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError(f"{name} must be timezone-aware")
        if self.trade_mode is not None and self.trade_mode not in VALID_TRADE_MODES:
            raise InvalidHeartbeat(f"Unsupported trade_mode {self.trade_mode!r}")
        if self.margin_mode is not None and self.margin_mode not in VALID_MARGIN_MODES:
            raise InvalidHeartbeat(f"Unsupported margin_mode {self.margin_mode!r}")
        if self.broker_timezone is not None:
            try:
                ZoneConverter(self.broker_timezone)
            except ValueError as exc:
                raise InvalidHeartbeat(str(exc)) from exc

    def status(self, now: datetime) -> AccountStatus:
        if self.last_heartbeat is not None and now - self.last_heartbeat <= HEARTBEAT_TIMEOUT:
            return AccountStatus.CONNECTED
        return AccountStatus.DISCONNECTED

    @classmethod
    def from_heartbeat(cls, user_id: str, heartbeat: Heartbeat, at: datetime) -> "BrokerAccount":
        """Build the account state a heartbeat received at ``at`` describes.

        Raises:
            InvalidHeartbeat: If login/server or optional mode/timezone fields are invalid.
        """
        server = heartbeat.server.strip()
        if heartbeat.login <= 0 or not server:
            raise InvalidHeartbeat("Heartbeat needs a positive login and a server name.")
        trade_mode = heartbeat.trade_mode.strip().lower() if heartbeat.trade_mode else None
        margin_mode = heartbeat.margin_mode.strip().lower() if heartbeat.margin_mode else None
        broker_timezone = heartbeat.broker_timezone.strip() if heartbeat.broker_timezone else None
        return cls(
            user_id=user_id,
            account_ref=account_ref(heartbeat.login, server),
            login=heartbeat.login,
            server=server,
            balance=heartbeat.balance,
            equity=heartbeat.equity,
            last_heartbeat=at,
            last_deal_at=None,
            terminal_build=heartbeat.terminal_build,
            trade_mode=trade_mode,
            margin_mode=margin_mode,
            broker_timezone=broker_timezone,
            order_execution_enabled=heartbeat.order_execution_enabled,
            allow_real_execution=heartbeat.allow_real_execution,
        )
