from datetime import datetime
from typing import Any, Protocol

from backtester_service.domain.models import Bar, CausalSignal


class StrategyGateway(Protocol):
    async def resolve_version(
        self, user_id: str, strategy_id: str, version_id: str | None
    ) -> dict[str, Any]: ...

    async def compute_signals(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        bars: list[Bar],
        params_override: dict[str, Any] | None = None,
    ) -> list[CausalSignal]: ...


class MarketDataSource(Protocol):
    async def load_candles(
        self,
        user_id: str,
        *,
        symbol: str,
        timeframe: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]: ...

    async def list_available_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]: ...

    async def request_candle_sync(
        self,
        user_id: str,
        *,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        account_ref: str | None = None,
    ) -> dict[str, Any]: ...

    async def get_candle_sync_status(self, user_id: str, command_id: str) -> dict[str, Any]: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    def new_id(self) -> str: ...
