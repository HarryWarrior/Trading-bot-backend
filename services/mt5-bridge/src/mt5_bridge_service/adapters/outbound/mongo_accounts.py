"""MongoDB broker account store (collection ``accounts``), keyed by ``(user_id, account_ref)``.

Balance and equity are stored as ``Decimal128`` and converted back exactly.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, IndexModel, ReturnDocument

from mt5_bridge_service.domain.account import BrokerAccount
from trading_shared.mongo import ensure_indexes


class MongoAccountRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["accounts"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("account_ref", ASCENDING)],
                    unique=True,
                    name="user_account_unique",
                ),
            ],
        )

    async def upsert_heartbeat(self, account: BrokerAccount) -> BrokerAccount:
        now: datetime | None = account.last_heartbeat
        doc = await self._col.find_one_and_update(
            {"user_id": account.user_id, "account_ref": account.account_ref},
            {
                "$set": {
                    "login": account.login,
                    "server": account.server,
                    "balance": Decimal128(account.balance),
                    "equity": Decimal128(account.equity),
                    "terminal_build": account.terminal_build,
                    "trade_mode": account.trade_mode,
                    "margin_mode": account.margin_mode,
                    "broker_timezone": account.broker_timezone,
                    "order_execution_enabled": account.order_execution_enabled,
                    "allow_real_execution": account.allow_real_execution,
                    "last_heartbeat": account.last_heartbeat,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "created_at": now,
                    "last_deal_at": None,
                    "live_armed": False,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return self._to_domain(doc)

    async def get_account(self, user_id: str, account_ref: str) -> BrokerAccount | None:
        doc = await self._col.find_one({"user_id": user_id, "account_ref": account_ref})
        return None if doc is None else self._to_domain(doc)

    async def list_for_user(self, user_id: str) -> list[BrokerAccount]:
        cursor = self._col.find({"user_id": user_id}).sort("account_ref", ASCENDING)
        return [self._to_domain(doc) async for doc in cursor]

    async def touch_last_deal(self, user_id: str, account_ref: str, at: datetime) -> None:
        # $max: a backfill of old deals never moves last_deal_at backwards; BSON null < date.
        await self._col.update_one(
            {"user_id": user_id, "account_ref": account_ref}, {"$max": {"last_deal_at": at}}
        )

    async def set_live_armed(
        self, user_id: str, account_ref: str, armed: bool
    ) -> BrokerAccount | None:
        doc = await self._col.find_one_and_update(
            {"user_id": user_id, "account_ref": account_ref},
            {"$set": {"live_armed": armed}},
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_domain(doc)

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> BrokerAccount:
        return BrokerAccount(
            user_id=doc["user_id"],
            account_ref=doc["account_ref"],
            login=doc["login"],
            server=doc["server"],
            balance=_dec(doc["balance"]),
            equity=_dec(doc["equity"]),
            last_heartbeat=doc.get("last_heartbeat"),
            last_deal_at=doc.get("last_deal_at"),
            terminal_build=doc.get("terminal_build"),
            trade_mode=doc.get("trade_mode"),
            margin_mode=doc.get("margin_mode"),
            broker_timezone=doc.get("broker_timezone"),
            live_armed=bool(doc.get("live_armed", False)),
            order_execution_enabled=bool(doc.get("order_execution_enabled", True)),
            allow_real_execution=bool(doc.get("allow_real_execution", False)),
        )


def _dec(value: Decimal128) -> Decimal:
    return value.to_decimal()
