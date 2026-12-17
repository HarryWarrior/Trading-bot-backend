"""MongoDB store for idempotent MT5 execution commands with atomic leasing."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel, ReturnDocument
from pymongo.errors import DuplicateKeyError

from mt5_bridge_service.domain.command import (
    FETCH_CANDLES_LEASE_SECONDS,
    BrokerCommand,
    CommandAck,
    CommandAction,
    CommandStatus,
    RetcodeClass,
)
from mt5_bridge_service.domain.errors import CommandNotFound, InvalidCommandAck
from trading_shared.mongo import ensure_indexes


def _to_d128(value: Decimal | None) -> Decimal128 | None:
    return None if value is None else Decimal128(value)


def _dec(value: Decimal128 | None) -> Decimal | None:
    return None if value is None else value.to_decimal()


class MongoCommandRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["broker_commands"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("command_id", ASCENDING)],
                    unique=True,
                    name="user_command_id_unique",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("account_ref", ASCENDING),
                        ("status", ASCENDING),
                        ("created_at", ASCENDING),
                    ],
                    name="user_account_status_created_idx",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("deployment_id", ASCENDING),
                        ("created_at", DESCENDING),
                    ],
                    name="user_deployment_created_idx",
                ),
            ],
        )

    async def enqueue_idempotent(self, command: BrokerCommand) -> tuple[BrokerCommand, bool]:
        doc = self._to_doc(command)
        try:
            await self._col.insert_one(doc)
        except DuplicateKeyError:
            existing = await self._col.find_one(
                {"user_id": command.user_id, "command_id": command.command_id}
            )
            assert existing is not None
            return self._to_domain(existing), False
        return command, True

    async def get(self, user_id: str, command_ref: str) -> BrokerCommand | None:
        doc = await self._col.find_one(
            {
                "user_id": user_id,
                "$or": [{"_id": command_ref}, {"command_id": command_ref}],
            }
        )
        return None if doc is None else self._to_domain(doc)

    async def list_for_user(
        self,
        user_id: str,
        *,
        account_ref: str | None = None,
        deployment_id: str | None = None,
        status: CommandStatus | None = None,
        limit: int = 100,
    ) -> list[BrokerCommand]:
        query: dict[str, Any] = {"user_id": user_id}
        if account_ref is not None:
            query["account_ref"] = account_ref
        if deployment_id is not None:
            query["deployment_id"] = deployment_id
        if status is not None:
            query["status"] = status.value
        cursor = self._col.find(query).sort("created_at", DESCENDING).limit(limit)
        return [self._to_domain(doc) async for doc in cursor]

    async def lease_next(
        self,
        user_id: str,
        account_ref: str,
        now: datetime,
        lease_seconds: int,
    ) -> BrokerCommand | None:
        await self._col.update_many(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "status": {"$in": [CommandStatus.PENDING.value, CommandStatus.LEASED.value]},
                "expires_at": {"$lte": now},
            },
            {"$set": {"status": CommandStatus.EXPIRED.value, "updated_at": now}},
        )
        doc = await self._col.find_one_and_update(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "expires_at": {"$gt": now},
                "$or": [
                    {"status": CommandStatus.PENDING.value},
                    {"status": CommandStatus.LEASED.value, "lease_expires_at": {"$lte": now}},
                ],
            },
            {
                "$set": {
                    "status": CommandStatus.LEASED.value,
                    "lease_expires_at": now + timedelta(seconds=lease_seconds),
                    "updated_at": now,
                }
            },
            sort=[("created_at", ASCENDING)],
            return_document=ReturnDocument.AFTER,
        )
        effective_fetch_lease = max(lease_seconds, FETCH_CANDLES_LEASE_SECONDS)
        if (
            doc is not None
            and doc.get("action") == CommandAction.FETCH_CANDLES.value
            and effective_fetch_lease > lease_seconds
        ):
            extended = await self._col.find_one_and_update(
                {
                    "_id": doc["_id"],
                    "user_id": user_id,
                    "status": CommandStatus.LEASED.value,
                },
                {"$set": {"lease_expires_at": now + timedelta(seconds=effective_fetch_lease)}},
                return_document=ReturnDocument.AFTER,
            )
            if extended is not None:
                doc = extended
        return None if doc is None else self._to_domain(doc)

    async def ack_command(
        self,
        user_id: str,
        command_ref: str,
        ack: CommandAck,
        now: datetime,
    ) -> BrokerCommand:
        current = await self.get(user_id, command_ref)
        if current is None:
            raise CommandNotFound(command_ref)
        next_cmd = current.apply_ack(ack, now)
        updated = await self._col.find_one_and_update(
            {
                "_id": current.id,
                "user_id": user_id,
                "status": {"$in": [CommandStatus.PENDING.value, CommandStatus.LEASED.value]},
            },
            {
                "$set": {
                    "status": next_cmd.status.value,
                    "retcode": next_cmd.retcode,
                    "retcode_class": (
                        next_cmd.retcode_class.value if next_cmd.retcode_class else None
                    ),
                    "message": next_cmd.message,
                    "deal_ticket": next_cmd.deal_ticket,
                    "position_ticket": next_cmd.position_ticket,
                    "fill_price": _to_d128(next_cmd.fill_price),
                    "updated_at": next_cmd.updated_at,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise InvalidCommandAck("Command was concurrently finalized")
        return self._to_domain(updated)

    async def has_active_commands(self, user_id: str, account_ref: str, now: datetime) -> bool:
        count = await self._col.count_documents(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "status": {"$in": [CommandStatus.PENDING.value, CommandStatus.LEASED.value]},
                "expires_at": {"$gt": now},
            },
            limit=1,
        )
        return count > 0

    @staticmethod
    def _to_doc(cmd: BrokerCommand) -> dict[str, Any]:
        return {
            "_id": cmd.id,
            "user_id": cmd.user_id,
            "account_ref": cmd.account_ref,
            "command_id": cmd.command_id,
            "deployment_id": cmd.deployment_id,
            "action": cmd.action.value,
            "symbol": cmd.symbol,
            "side": cmd.side,
            "volume_lots": _to_d128(cmd.volume_lots),
            "sl": _to_d128(cmd.sl),
            "tp": _to_d128(cmd.tp),
            "position_ticket": cmd.position_ticket,
            "magic": cmd.magic,
            "comment": cmd.comment,
            "timeframe": cmd.timeframe,
            "start_time": cmd.start_time,
            "end_time": cmd.end_time,
            "status": cmd.status.value,
            "retcode": cmd.retcode,
            "retcode_class": cmd.retcode_class.value if cmd.retcode_class else None,
            "message": cmd.message,
            "deal_ticket": cmd.deal_ticket,
            "fill_price": _to_d128(cmd.fill_price),
            "created_at": cmd.created_at,
            "updated_at": cmd.updated_at,
            "lease_expires_at": cmd.lease_expires_at,
            "expires_at": cmd.expires_at,
        }

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> BrokerCommand:
        raw_rc = doc.get("retcode_class")
        return BrokerCommand(
            id=doc["_id"],
            user_id=doc["user_id"],
            account_ref=doc["account_ref"],
            command_id=doc["command_id"],
            deployment_id=doc["deployment_id"],
            action=CommandAction(doc["action"]),
            symbol=doc["symbol"],
            side=doc.get("side"),
            volume_lots=_dec(doc.get("volume_lots")),
            sl=_dec(doc.get("sl")),
            tp=_dec(doc.get("tp")),
            position_ticket=doc.get("position_ticket"),
            magic=doc.get("magic", 3001),
            comment=doc.get("comment", ""),
            timeframe=doc.get("timeframe"),
            start_time=doc.get("start_time"),
            end_time=doc.get("end_time"),
            status=CommandStatus(doc["status"]),
            retcode=doc.get("retcode"),
            retcode_class=RetcodeClass(raw_rc) if raw_rc else None,
            message=doc.get("message", ""),
            deal_ticket=doc.get("deal_ticket"),
            fill_price=_dec(doc.get("fill_price")),
            created_at=doc.get("created_at"),
            updated_at=doc.get("updated_at"),
            lease_expires_at=doc.get("lease_expires_at"),
            expires_at=doc.get("expires_at"),
        )
