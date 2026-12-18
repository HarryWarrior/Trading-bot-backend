from datetime import UTC, datetime

from mt5_bridge_service.application.ports.markets import MarketRepository
from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot


class ListCandles:
    def __init__(self, markets: MarketRepository) -> None:
        self._markets = markets

    async def execute(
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
        return await self._markets.list_candles(
            user_id,
            symbol=symbol.strip().upper() if symbol else None,
            timeframe=timeframe.strip().upper() if timeframe else None,
            account_ref=account_ref.strip() if account_ref else None,
            start=start.astimezone(UTC) if start is not None else None,
            end=end.astimezone(UTC) if end is not None else None,
            limit=max(1, min(limit, 50000)),
        )


class ListCandleSymbols:
    def __init__(self, markets: MarketRepository) -> None:
        self._markets = markets

    async def execute(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        return await self._markets.list_candle_symbols(user_id)


class ListQuotes:
    def __init__(self, markets: MarketRepository) -> None:
        self._markets = markets

    async def execute(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        symbol: str | None = None,
    ) -> list[QuoteSnapshot]:
        return await self._markets.list_quotes(
            user_id,
            account_ref=account_ref.strip() if account_ref else None,
            symbol=symbol.strip().upper() if symbol else None,
        )


class ListPositions:
    def __init__(self, markets: MarketRepository) -> None:
        self._markets = markets

    async def execute(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        magic: int | None = None,
    ) -> list[OpenPositionSnapshot]:
        return await self._markets.list_positions(
            user_id,
            account_ref=account_ref.strip() if account_ref else None,
            magic=magic,
        )
