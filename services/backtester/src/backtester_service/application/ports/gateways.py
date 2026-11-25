from datetime import datetime
from typing import Any, Protocol

from backtester_service.domain.models import Bar, CausalSignal


class StrategyGateway(Protocol):
    async def resolve_version(
        self, user_id: str, strategy_id: str, version_id: str | None
    ) -> dict[str, Any]: ...

    async def compute_signals(
        self, user_id: str, strategy_id: str, version_id: str, bars: list[Bar]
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


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    def new_id(self) -> str: ...
