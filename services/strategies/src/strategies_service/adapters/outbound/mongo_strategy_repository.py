"""MongoDB repository for strategies and strategy versions (``strategies_db``)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel, ReturnDocument

from strategies_service.domain.models import StrategyVersion, UserStrategy
from trading_shared.envelope import PageParams
from trading_shared.mongo import ensure_indexes


class MongoStrategyRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._strategies = db["strategies"]
        self._versions = db["strategy_versions"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._strategies,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("name_lower", ASCENDING)],
                    unique=True,
                    name="user_strategy_name_unique",
                ),
                IndexModel(
                    [("user_id", ASCENDING), ("created_at", DESCENDING)],
                    name="user_created",
                ),
                IndexModel(
                    [("user_id", ASCENDING), ("kind", ASCENDING), ("updated_at", DESCENDING)],
                    name="user_kind_updated",
                ),
            ],
        )
        await ensure_indexes(
            self._versions,
            [
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("strategy_id", ASCENDING),
                        ("version_number", DESCENDING),
                    ],
                    unique=True,
                    name="user_strategy_version_unique",
                ),
                IndexModel(
                    [("user_id", ASCENDING), ("definition_sha256", ASCENDING)],
                    name="user_definition_sha256",
                ),
            ],
        )

    async def create_strategy(
        self, strategy: UserStrategy, initial_version: StrategyVersion
    ) -> None:
        await self._strategies.insert_one(
            {
                "_id": strategy.id,
                "user_id": strategy.user_id,
                "name": strategy.name,
                "name_lower": strategy.name.strip().lower(),
                "kind": strategy.kind,
                "template_key": strategy.template_key,
                "blueprint_key": strategy.blueprint_key,
                "description": strategy.description,
                "active_version": strategy.active_version,
                "active_version_id": strategy.active_version_id or initial_version.id,
                "is_favorite": strategy.is_favorite,
                "is_locked": strategy.is_locked,
                "locked_at": strategy.locked_at,
                "locked_reason": strategy.locked_reason,
                "created_at": strategy.created_at,
                "updated_at": strategy.updated_at,
            }
        )
        await self._versions.insert_one(self._version_doc(initial_version))

    async def get_strategy(self, user_id: str, strategy_id: str) -> UserStrategy | None:
        doc = await self._strategies.find_one({"_id": strategy_id, "user_id": user_id})
        return None if doc is None else self._to_strategy(doc)

    async def find_by_name(self, user_id: str, name: str) -> UserStrategy | None:
        doc = await self._strategies.find_one(
            {"user_id": user_id, "name_lower": name.strip().lower()}
        )
        return None if doc is None else self._to_strategy(doc)

    async def list_strategies(
        self,
        user_id: str,
        params: PageParams,
        *,
        favorites_only: bool = False,
        locked_only: bool = False,
    ) -> tuple[list[UserStrategy], int]:
        query: dict[str, Any] = {"user_id": user_id}
        if favorites_only:
            query["is_favorite"] = True
        if locked_only:
            query["is_locked"] = True
        if params.q:
            pattern = re.escape(params.q.strip())
            query["$or"] = [
                {"name": {"$regex": pattern, "$options": "i"}},
                {"template_key": {"$regex": pattern, "$options": "i"}},
                {"blueprint_key": {"$regex": pattern, "$options": "i"}},
                {"kind": {"$regex": pattern, "$options": "i"}},
            ]
        total = await self._strategies.count_documents(query)
        direction = DESCENDING if params.sort_dir == "desc" else ASCENDING
        sort_field = "name_lower" if params.sort_by == "name" else "created_at"
        cursor = (
            self._strategies.find(query)
            .sort([(sort_field, direction), ("_id", direction)])
            .skip((params.page - 1) * params.page_size)
            .limit(params.page_size)
        )
        return [self._to_strategy(doc) async for doc in cursor], total

    async def set_favorite(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_favorite: bool,
        updated_at: datetime,
    ) -> UserStrategy | None:
        doc = await self._strategies.find_one_and_update(
            {"_id": strategy_id, "user_id": user_id},
            {"$set": {"is_favorite": bool(is_favorite), "updated_at": updated_at}},
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_strategy(doc)

    async def set_lock(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_locked: bool,
        locked_at: datetime | None,
        locked_reason: str | None,
        updated_at: datetime,
    ) -> UserStrategy | None:
        doc = await self._strategies.find_one_and_update(
            {"_id": strategy_id, "user_id": user_id},
            {
                "$set": {
                    "is_locked": bool(is_locked),
                    "locked_at": locked_at,
                    "locked_reason": locked_reason,
                    "updated_at": updated_at,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_strategy(doc)

    async def add_version(self, user_id: str, version: StrategyVersion) -> None:
        await self._versions.insert_one(self._version_doc(version))
        await self._strategies.update_one(
            {"_id": version.strategy_id, "user_id": user_id},
            {
                "$set": {
                    "active_version": version.version_number,
                    "active_version_id": version.id,
                    "updated_at": version.created_at,
                }
            },
        )

    async def list_versions(self, user_id: str, strategy_id: str) -> list[StrategyVersion]:
        cursor = self._versions.find({"user_id": user_id, "strategy_id": strategy_id}).sort(
            "version_number", DESCENDING
        )
        return [self._to_version(doc) async for doc in cursor]

    async def get_version(
        self, user_id: str, strategy_id: str, version_id: str
    ) -> StrategyVersion | None:
        doc = await self._versions.find_one(
            {"_id": version_id, "user_id": user_id, "strategy_id": strategy_id}
        )
        return None if doc is None else self._to_version(doc)

    async def update_last_rigor_run_id(
        self, user_id: str, strategy_id: str, version_id: str, run_id: str
    ) -> None:
        await self._versions.update_one(
            {"_id": version_id, "user_id": user_id, "strategy_id": strategy_id},
            {"$set": {"last_rigor_run_id": run_id}},
        )

    @staticmethod
    def _version_doc(v: StrategyVersion) -> dict[str, Any]:
        return {
            "_id": v.id,
            "user_id": v.user_id,
            "strategy_id": v.strategy_id,
            "version_number": v.version_number,
            "kind": v.kind,
            "template_key": v.template_key,
            "params": v.params,
            "causality_mode": v.causality_mode,
            "notes": v.notes,
            "risk_config": v.risk_config,
            "execution_guards": v.execution_guards,
            "definition": v.definition,
            "definition_sha256": v.definition_sha256,
            "warmup_bars": v.warmup_bars,
            "last_rigor_run_id": v.last_rigor_run_id,
            "created_at": v.created_at,
            "updated_at": v.created_at,
        }

    @staticmethod
    def _to_strategy(doc: dict[str, Any]) -> UserStrategy:
        return UserStrategy(
            id=doc["_id"],
            user_id=doc["user_id"],
            name=doc["name"],
            template_key=doc.get("template_key"),
            description=doc.get("description"),
            active_version=int(doc["active_version"]),
            created_at=doc["created_at"],
            updated_at=doc["updated_at"],
            kind=doc.get("kind", "template"),
            blueprint_key=doc.get("blueprint_key"),
            active_version_id=doc.get("active_version_id"),
            is_favorite=bool(doc.get("is_favorite", False)),
            is_locked=bool(doc.get("is_locked", False)),
            locked_at=doc.get("locked_at"),
            locked_reason=doc.get("locked_reason"),
        )

    @staticmethod
    def _to_version(doc: dict[str, Any]) -> StrategyVersion:
        kind = doc.get("kind") or (
            "custom_dsl" if doc.get("definition") is not None else "template"
        )
        return StrategyVersion(
            id=doc["_id"],
            user_id=doc["user_id"],
            strategy_id=doc["strategy_id"],
            version_number=int(doc["version_number"]),
            template_key=doc.get("template_key"),
            params=dict(doc.get("params", {})),
            causality_mode=doc["causality_mode"],
            notes=doc.get("notes"),
            created_at=doc["created_at"],
            risk_config=doc.get("risk_config"),
            execution_guards=doc.get("execution_guards"),
            kind=kind,
            definition=doc.get("definition"),
            definition_sha256=doc.get("definition_sha256"),
            warmup_bars=int(doc.get("warmup_bars", 0)),
            last_rigor_run_id=doc.get("last_rigor_run_id"),
        )
