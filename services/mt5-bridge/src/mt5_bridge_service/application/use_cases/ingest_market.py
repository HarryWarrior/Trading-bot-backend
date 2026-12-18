from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from mt5_bridge_service.application.ports.accounts import AccountRepository
from mt5_bridge_service.application.ports.clock import Clock
from mt5_bridge_service.application.ports.markets import MarketRepository
from mt5_bridge_service.domain.account import account_ref
from mt5_bridge_service.domain.errors import InvalidMarketPayload
from mt5_bridge_service.domain.market import MarketCandle, QuoteSnapshot
from mt5_bridge_service.domain.time import ZoneConverter

MAX_CANDLES_PER_REQUEST = 1000
MAX_QUOTES_PER_REQUEST = 200


@dataclass(frozen=True)
class RawCandleInput:
    symbol: str
    timeframe: str
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    tick_volume: int
    spread_points: int = 0


@dataclass(frozen=True)
class RawQuoteInput:
    symbol: str
    bid: Decimal
    ask: Decimal
    spread_points: int
    point: Decimal
    contract_size: Decimal
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal
    tick_time: datetime
    tick_size: Decimal | None = None
    tick_value: Decimal | None = None
    stops_level: int = 0
    freeze_level: int = 0
    market_open: bool = True


@dataclass(frozen=True)
class IngestMarketResult:
    candles_upserted: int
    quotes_upserted: int


def _normalize_utc(value: datetime, converter: ZoneConverter | None, field: str) -> datetime:
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(UTC)
    if converter is None:
        raise InvalidMarketPayload(
            f"{field} must include timezone offset or account must configure broker_timezone"
        )
    return converter.to_utc(value)


class IngestMarket:
    def __init__(
        self, markets: MarketRepository, accounts: AccountRepository, clock: Clock
    ) -> None:
        self._markets = markets
        self._accounts = accounts
        self._clock = clock

    async def execute(
        self,
        user_id: str,
        account_login: int,
        server: str,
        candles: list[RawCandleInput],
        quotes: list[RawQuoteInput],
    ) -> IngestMarketResult:
        clean_server = server.strip()
        if account_login <= 0 or not clean_server:
            raise InvalidMarketPayload("account_login and server are required")
        if len(candles) > MAX_CANDLES_PER_REQUEST:
            raise InvalidMarketPayload(f"At most {MAX_CANDLES_PER_REQUEST} candles per request")
        if len(quotes) > MAX_QUOTES_PER_REQUEST:
            raise InvalidMarketPayload(f"At most {MAX_QUOTES_PER_REQUEST} quotes per request")

        ref = account_ref(account_login, clean_server)
        account = await self._accounts.get_account(user_id, ref)
        converter = (
            ZoneConverter(account.broker_timezone)
            if account is not None and account.broker_timezone
            else None
        )
        now = self._clock.now().astimezone(UTC)

        try:
            domain_candles = [
                MarketCandle(
                    user_id=user_id,
                    account_ref=ref,
                    symbol=c.symbol.strip().upper(),
                    timeframe=c.timeframe.strip().upper(),
                    time=_normalize_utc(c.time, converter, "candle.time"),
                    open=c.open,
                    high=c.high,
                    low=c.low,
                    close=c.close,
                    tick_volume=c.tick_volume,
                    spread_points=c.spread_points,
                )
                for c in candles
            ]
            domain_quotes = [
                QuoteSnapshot(
                    user_id=user_id,
                    account_ref=ref,
                    symbol=q.symbol.strip().upper(),
                    bid=q.bid,
                    ask=q.ask,
                    spread_points=q.spread_points,
                    point=q.point,
                    contract_size=q.contract_size,
                    volume_min=q.volume_min,
                    volume_step=q.volume_step,
                    volume_max=q.volume_max,
                    tick_time=_normalize_utc(q.tick_time, converter, "quote.tick_time"),
                    received_at=now,
                    tick_size=q.tick_size,
                    tick_value=q.tick_value,
                    stops_level=q.stops_level,
                    freeze_level=q.freeze_level,
                    market_open=q.market_open,
                )
                for q in quotes
            ]
        except ValueError as exc:
            raise InvalidMarketPayload(str(exc)) from exc

        candles_count = await self._markets.upsert_candles(domain_candles)
        quotes_count = await self._markets.upsert_quotes(domain_quotes)
        return IngestMarketResult(candles_upserted=candles_count, quotes_upserted=quotes_count)
