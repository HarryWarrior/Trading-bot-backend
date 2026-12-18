from datetime import datetime
from typing import Protocol

from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot


class MarketRepository(Protocol):
    async def upsert_candles(self, candles: list[MarketCandle]) -> int:
        """Idempotently upsert closed OHLCV bars; returns number of processed candles."""
        ...

    async def upsert_quotes(self, quotes: list[QuoteSnapshot]) -> int:
        """Upsert latest symbol quote snapshots; returns number of processed quotes."""
        ...

    async def replace_open_positions(
        self, user_id: str, account_ref: str, positions: list[OpenPositionSnapshot]
    ) -> None:
        """Atomically replace open position snapshots for ``(user_id, account_ref)``."""
        ...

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
        """List stored candles for ``user_id`` ordered oldest-to-newest by ``time``."""
        ...

    async def list_candle_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        """Summarize stored candle ``(symbol, timeframe, count, first_time, last_time)`` for ``user_id``."""
        ...

    async def list_quotes(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        symbol: str | None = None,
    ) -> list[QuoteSnapshot]:
        """List latest quotes for ``user_id`` ordered by ``symbol``."""
        ...

    async def list_positions(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        magic: int | None = None,
    ) -> list[OpenPositionSnapshot]:
        """List latest open position snapshots for ``user_id`` ordered by ``ticket``."""
        ...
