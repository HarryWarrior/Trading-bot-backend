"""MongoDB storage for EA market candles, live quotes, and open positions."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, IndexModel, UpdateOne

from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot
from trading_shared.mongo import ensure_indexes


def _dec(value: Decimal128 | None) -> Decimal | None:
    return None if value is None else value.to_decimal()


def _to_d128(value: Decimal | None) -> Decimal128 | None:
    return None if value is None else Decimal128(value)


class MongoMarketRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._candles = db["market_candles"]
        self._quotes = db["live_quotes"]
        self._positions = db["open_positions"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._candles,
            [
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("account_ref", ASCENDING),
                        ("symbol", ASCENDING),
                        ("timeframe", ASCENDING),
                        ("time", ASCENDING),
                    ],
                    unique=True,
                    name="user_account_symbol_tf_time_unique",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("symbol", ASCENDING),
                        ("timeframe", ASCENDING),
                        ("time", ASCENDING),
                    ],
                    name="user_symbol_tf_time_idx",
                ),
            ],
        )
        await ensure_indexes(
            self._quotes,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("account_ref", ASCENDING), ("symbol", ASCENDING)],
                    unique=True,
                    name="user_account_symbol_unique",
                ),
            ],
        )
        await ensure_indexes(
            self._positions,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("account_ref", ASCENDING), ("ticket", ASCENDING)],
                    unique=True,
                    name="user_account_ticket_unique",
                ),
            ],
        )

    async def upsert_candles(self, candles: list[MarketCandle]) -> int:
        if not candles:
            return 0
        ops = [
            UpdateOne(
                {
                    "user_id": c.user_id,
                    "account_ref": c.account_ref,
                    "symbol": c.symbol,
                    "timeframe": c.timeframe,
                    "time": c.time,
                },
                {
                    "$set": {
                        "open": Decimal128(c.open),
                        "high": Decimal128(c.high),
                        "low": Decimal128(c.low),
                        "close": Decimal128(c.close),
                        "tick_volume": c.tick_volume,
                        "spread_points": c.spread_points,
                    }
                },
                upsert=True,
            )
            for c in candles
        ]
        await self._candles.bulk_write(ops, ordered=False)
        return len(candles)

    async def upsert_quotes(self, quotes: list[QuoteSnapshot]) -> int:
        if not quotes:
            return 0
        ops = [
            UpdateOne(
                {"user_id": q.user_id, "account_ref": q.account_ref, "symbol": q.symbol},
                {
                    "$set": {
                        "bid": Decimal128(q.bid),
                        "ask": Decimal128(q.ask),
                        "spread_points": q.spread_points,
                        "point": Decimal128(q.point),
                        "contract_size": Decimal128(q.contract_size),
                        "volume_min": Decimal128(q.volume_min),
                        "volume_step": Decimal128(q.volume_step),
                        "volume_max": Decimal128(q.volume_max),
                        "tick_size": _to_d128(q.tick_size),
                        "tick_value": _to_d128(q.tick_value),
                        "stops_level": q.stops_level,
                        "freeze_level": q.freeze_level,
                        "market_open": q.market_open,
                        "tick_time": q.tick_time,
                        "received_at": q.received_at,
                    }
                },
                upsert=True,
            )
            for q in quotes
        ]
        await self._quotes.bulk_write(ops, ordered=False)
        return len(quotes)

    async def replace_open_positions(
        self, user_id: str, account_ref: str, positions: list[OpenPositionSnapshot]
    ) -> None:
        tickets = [p.ticket for p in positions]
        await self._positions.delete_many(
            {"user_id": user_id, "account_ref": account_ref, "ticket": {"$nin": tickets}}
        )
        if not positions:
            return
        ops = [
            UpdateOne(
                {"user_id": p.user_id, "account_ref": p.account_ref, "ticket": p.ticket},
                {
                    "$set": {
                        "symbol": p.symbol,
                        "side": p.side,
                        "volume_lots": Decimal128(p.volume_lots),
                        "open_price": Decimal128(p.open_price),
                        "sl": _to_d128(p.sl),
                        "tp": _to_d128(p.tp),
                        "profit": Decimal128(p.profit),
                        "magic": p.magic,
                        "comment": p.comment,
                        "opened_at": p.opened_at,
                        "updated_at": p.updated_at,
                    }
                },
                upsert=True,
            )
            for p in positions
        ]
        await self._positions.bulk_write(ops, ordered=False)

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
        query: dict[str, Any] = {"user_id": user_id}
        if symbol is not None:
            query["symbol"] = symbol
        if timeframe is not None:
            query["timeframe"] = timeframe
        if account_ref is not None:
            query["account_ref"] = account_ref
        if start is not None or end is not None:
            time_filter: dict[str, datetime] = {}
            if start is not None:
                time_filter["$gte"] = start
            if end is not None:
                time_filter["$lte"] = end
            query["time"] = time_filter
        cursor = self._candles.find(query).sort("time", ASCENDING).limit(limit)
        return [self._candle_from_doc(doc) async for doc in cursor]

    async def list_candle_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        pipeline = [
            {"$match": {"user_id": user_id}},
            {
                "$group": {
                    "_id": {"symbol": "$symbol", "timeframe": "$timeframe"},
                    "count": {"$sum": 1},
                    "first_time": {"$min": "$time"},
                    "last_time": {"$max": "$time"},
                }
            },
            {"$sort": {"_id.symbol": ASCENDING, "_id.timeframe": ASCENDING}},
        ]
        rows: list[tuple[str, str, int, datetime | None, datetime | None]] = []
        async for doc in self._candles.aggregate(pipeline):
            key = doc["_id"]
            rows.append(
                (
                    key["symbol"],
                    key["timeframe"],
                    int(doc["count"]),
                    doc.get("first_time"),
                    doc.get("last_time"),
                )
            )
        return rows

    async def list_quotes(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        symbol: str | None = None,
    ) -> list[QuoteSnapshot]:
        query: dict[str, Any] = {"user_id": user_id}
        if account_ref is not None:
            query["account_ref"] = account_ref
        if symbol is not None:
            query["symbol"] = symbol
        cursor = self._quotes.find(query).sort("symbol", ASCENDING)
        return [self._quote_from_doc(doc) async for doc in cursor]

    async def list_positions(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        magic: int | None = None,
    ) -> list[OpenPositionSnapshot]:
        query: dict[str, Any] = {"user_id": user_id}
        if account_ref is not None:
            query["account_ref"] = account_ref
        if magic is not None:
            query["magic"] = magic
        cursor = self._positions.find(query).sort("ticket", ASCENDING)
        return [self._position_from_doc(doc) async for doc in cursor]

    @staticmethod
    def _candle_from_doc(doc: dict[str, Any]) -> MarketCandle:
        return MarketCandle(
            user_id=doc["user_id"],
            account_ref=doc["account_ref"],
            symbol=doc["symbol"],
            timeframe=doc["timeframe"],
            time=doc["time"],
            open=doc["open"].to_decimal(),
            high=doc["high"].to_decimal(),
            low=doc["low"].to_decimal(),
            close=doc["close"].to_decimal(),
            tick_volume=doc["tick_volume"],
            spread_points=doc.get("spread_points", 0),
        )

    @staticmethod
    def _quote_from_doc(doc: dict[str, Any]) -> QuoteSnapshot:
        return QuoteSnapshot(
            user_id=doc["user_id"],
            account_ref=doc["account_ref"],
            symbol=doc["symbol"],
            bid=doc["bid"].to_decimal(),
            ask=doc["ask"].to_decimal(),
            spread_points=doc["spread_points"],
            point=doc["point"].to_decimal(),
            contract_size=doc["contract_size"].to_decimal(),
            volume_min=doc["volume_min"].to_decimal(),
            volume_step=doc["volume_step"].to_decimal(),
            volume_max=doc["volume_max"].to_decimal(),
            tick_time=doc["tick_time"],
            received_at=doc["received_at"],
            tick_size=_dec(doc.get("tick_size")),
            tick_value=_dec(doc.get("tick_value")),
            stops_level=int(doc.get("stops_level", 0)),
            freeze_level=int(doc.get("freeze_level", 0)),
            market_open=bool(doc.get("market_open", True)),
        )

    @staticmethod
    def _position_from_doc(doc: dict[str, Any]) -> OpenPositionSnapshot:
        return OpenPositionSnapshot(
            user_id=doc["user_id"],
            account_ref=doc["account_ref"],
            ticket=doc["ticket"],
            symbol=doc["symbol"],
            side=doc["side"],
            volume_lots=doc["volume_lots"].to_decimal(),
            open_price=doc["open_price"].to_decimal(),
            sl=_dec(doc.get("sl")),
            tp=_dec(doc.get("tp")),
            profit=doc["profit"].to_decimal(),
            magic=doc["magic"],
            comment=doc.get("comment", ""),
            opened_at=doc["opened_at"],
            updated_at=doc["updated_at"],
        )
