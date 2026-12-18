"""MongoDB distributed lease repository for ExecutionRunnerLoop."""

from __future__ import annotations

from datetime import datetime, timedelta

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, IndexModel, ReturnDocument
from pymongo.errors import DuplicateKeyError

from trading_shared.mongo import ensure_indexes


class MongoLeaseRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._collection = db["runner_leases"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._collection,
            [
                IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0, name="lease_ttl_idx"),
            ],
        )

    async def try_acquire(self, key: str, owner_id: str, ttl_seconds: int, now: datetime) -> bool:
        expires_at = now + timedelta(seconds=ttl_seconds)
        try:
            doc = await self._collection.find_one_and_update(
                {
                    "_id": key,
                    "$or": [
                        {"expires_at": {"$lte": now}},
                        {"owner_id": owner_id},
                    ],
                },
                {
                    "$set": {
                        "owner_id": owner_id,
                        "expires_at": expires_at,
                        "updated_at": now,
                    }
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            return doc is not None and doc.get("owner_id") == owner_id
        except DuplicateKeyError:
            return False

    async def release(self, key: str, owner_id: str) -> None:
        await self._collection.delete_one({"_id": key, "owner_id": owner_id})
