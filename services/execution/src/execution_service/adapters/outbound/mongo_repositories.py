"""MongoDB ExecutionStore: deployments, frozen mandates, hash-chained events, kill switches."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel

from execution_service.domain.circuit_breaker import CircuitBreaker
from execution_service.domain.deployment import Deployment, DeploymentMode, DeploymentStatus
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import GENESIS_HASH, SessionRecord, build_session_record
from execution_service.domain.mandate import Mandate
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.reconcile import ExpectedPositionView
from trading_shared.mongo import ensure_indexes


def _d128(val: Decimal | None) -> Decimal128 | None:
    return None if val is None else Decimal128(val)


def _dec(val: Decimal128 | None) -> Decimal | None:
    return None if val is None else val.to_decimal()


class MongoExecutionStore:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._deployments = db["deployments"]
        self._mandates = db["mandates"]
        self._events = db["deployment_events"]
        self._kill_switches = db["kill_switches"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._deployments,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("created_at", DESCENDING)],
                    name="user_created_idx",
                ),
            ],
        )
        await ensure_indexes(
            self._mandates,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("deployment_id", ASCENDING)],
                    name="user_deployment_idx",
                ),
            ],
        )
        await ensure_indexes(
            self._events,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("deployment_id", ASCENDING), ("seq", ASCENDING)],
                    unique=True,
                    name="user_dep_seq_unique",
                ),
            ],
        )

    async def create_deployment(self, deployment: Deployment) -> None:
        await self._deployments.insert_one(self._dep_to_doc(deployment))

    async def save_deployment(self, deployment: Deployment) -> None:
        doc = self._dep_to_doc(deployment)
        doc.pop("_id", None)
        await self._deployments.update_one(
            {"_id": deployment.id, "user_id": deployment.user_id},
            {"$set": doc},
            upsert=True,
        )

    async def get_deployment(self, user_id: str, deployment_id: str) -> Deployment | None:
        doc = await self._deployments.find_one({"_id": deployment_id, "user_id": user_id})
        return None if doc is None else self._dep_from_doc(doc)

    async def list_deployments(self, user_id: str) -> list[Deployment]:
        cursor = self._deployments.find({"user_id": user_id}).sort("created_at", DESCENDING)
        return [self._dep_from_doc(doc) async for doc in cursor]

    async def save_mandate(self, mandate: Mandate) -> None:
        await self._mandates.replace_one(
            {"_id": mandate.id, "user_id": mandate.user_id},
            {
                "_id": mandate.id,
                "user_id": mandate.user_id,
                "deployment_id": mandate.deployment_id,
                "account_ref": mandate.account_ref,
                "expected_trade_mode": mandate.expected_trade_mode,
                "max_daily_loss_usd": Decimal128(mandate.max_daily_loss_usd),
                "max_position_lots": Decimal128(mandate.max_position_lots),
                "max_open_positions": mandate.max_open_positions,
                "allowed_symbols": list(mandate.allowed_symbols),
                "expires_at": mandate.expires_at,
                "consent_token_sha256": mandate.consent_token_sha256,
                "issued_at": mandate.issued_at,
                "revoked_at": mandate.revoked_at,
            },
            upsert=True,
        )

    async def get_mandate(self, user_id: str, mandate_id: str) -> Mandate | None:
        doc = await self._mandates.find_one({"_id": mandate_id, "user_id": user_id})
        if doc is None:
            return None
        return Mandate(
            id=doc["_id"],
            user_id=doc["user_id"],
            deployment_id=doc["deployment_id"],
            account_ref=doc["account_ref"],
            expected_trade_mode=doc["expected_trade_mode"],
            max_daily_loss_usd=doc["max_daily_loss_usd"].to_decimal(),
            max_position_lots=doc["max_position_lots"].to_decimal(),
            max_open_positions=doc["max_open_positions"],
            allowed_symbols=tuple(doc["allowed_symbols"]),
            expires_at=doc["expires_at"],
            consent_token_sha256=doc["consent_token_sha256"],
            issued_at=doc["issued_at"],
            revoked_at=doc.get("revoked_at"),
        )

    async def append_event(
        self,
        *,
        record_id: str,
        user_id: str,
        deployment_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: datetime,
    ) -> SessionRecord:
        last = await self._events.find_one(
            {"user_id": user_id, "deployment_id": deployment_id},
            sort=[("seq", DESCENDING)],
        )
        seq = 1 if last is None else int(last["seq"]) + 1
        prev_hash = GENESIS_HASH if last is None else last["record_hash"]
        rec = build_session_record(
            id=record_id,
            user_id=user_id,
            deployment_id=deployment_id,
            seq=seq,
            event_type=event_type,
            payload=payload,
            prev_hash=prev_hash,
            created_at=created_at,
        )
        await self._events.insert_one(
            {
                "_id": rec.id,
                "user_id": rec.user_id,
                "deployment_id": rec.deployment_id,
                "seq": rec.seq,
                "event_type": rec.event_type,
                "payload": rec.payload,
                "prev_hash": rec.prev_hash,
                "record_hash": rec.record_hash,
                "created_at": rec.created_at,
            }
        )
        return rec

    async def list_events(self, user_id: str, deployment_id: str) -> list[SessionRecord]:
        cursor = self._events.find({"user_id": user_id, "deployment_id": deployment_id}).sort(
            "seq", ASCENDING
        )
        return [
            SessionRecord(
                id=doc["_id"],
                user_id=doc["user_id"],
                deployment_id=doc["deployment_id"],
                seq=doc["seq"],
                event_type=doc["event_type"],
                payload=dict(doc["payload"]),
                prev_hash=doc["prev_hash"],
                record_hash=doc["record_hash"],
                created_at=doc["created_at"],
            )
            async for doc in cursor
        ]

    async def get_kill_switch(self, user_id: str) -> KillSwitchState | None:
        doc = await self._kill_switches.find_one({"_id": user_id})
        if doc is None:
            return None
        return KillSwitchState(
            user_id=doc["user_id"],
            active=doc["active"],
            reason=doc["reason"],
            activated_at=doc.get("activated_at"),
            updated_at=doc["updated_at"],
        )

    async def save_kill_switch(self, state: KillSwitchState) -> None:
        await self._kill_switches.replace_one(
            {"_id": state.user_id},
            {
                "_id": state.user_id,
                "user_id": state.user_id,
                "active": state.active,
                "reason": state.reason,
                "activated_at": state.activated_at,
                "updated_at": state.updated_at,
            },
            upsert=True,
        )

    @staticmethod
    def _dep_to_doc(dep: Deployment) -> dict[str, Any]:
        return {
            "_id": dep.id,
            "user_id": dep.user_id,
            "name": dep.name,
            "strategy_id": dep.strategy_id,
            "strategy_version_id": dep.strategy_version_id,
            "template_key": dep.template_key,
            "strategy_kind": dep.strategy_kind,
            "definition_sha256": dep.definition_sha256,
            "symbol": dep.symbol,
            "timeframe": dep.timeframe,
            "account_ref": dep.account_ref,
            "mode": dep.mode.value,
            "status": dep.status.value,
            "min_paper_trades": dep.min_paper_trades,
            "paper_trades_count": dep.paper_trades_count,
            "daily_realized_loss_usd": Decimal128(dep.daily_realized_loss_usd),
            "daily_loss_date": dep.daily_loss_date,
            "open_positions": [
                {
                    "position_ticket": p.position_ticket,
                    "symbol": p.symbol,
                    "side": p.side,
                    "volume_lots": Decimal128(p.volume_lots),
                    "entry_price": Decimal128(p.entry_price),
                    "sl": _d128(p.sl),
                    "tp": _d128(p.tp),
                }
                for p in dep.open_positions
            ],
            "pending_commands": [
                {
                    "command_id": pc.command_id,
                    "broker_command_id": pc.broker_command_id,
                    "symbol": pc.symbol,
                    "side": pc.side,
                    "volume_lots": Decimal128(pc.volume_lots),
                    "sl": _d128(pc.sl),
                    "tp": _d128(pc.tp),
                }
                for pc in dep.pending_commands
            ],
            "active_mandate_id": dep.active_mandate_id,
            "has_unresolved_mismatch": dep.has_unresolved_mismatch,
            "last_bar_time": dep.last_bar_time,
            "last_error": dep.last_error,
            "circuit_breaker": {
                "failure_count": dep.circuit_breaker.failure_count,
                "threshold": dep.circuit_breaker.threshold,
                "opened_until": dep.circuit_breaker.opened_until,
            },
            "created_at": dep.created_at,
            "updated_at": dep.updated_at,
        }

    @staticmethod
    def _dep_from_doc(doc: dict[str, Any]) -> Deployment:
        cb = doc.get("circuit_breaker") or {}
        return Deployment(
            id=doc["_id"],
            user_id=doc["user_id"],
            name=doc["name"],
            strategy_id=doc["strategy_id"],
            strategy_version_id=doc["strategy_version_id"],
            template_key=doc.get("template_key"),
            strategy_kind=doc.get("strategy_kind", "template"),
            definition_sha256=doc.get("definition_sha256"),
            symbol=doc["symbol"],
            timeframe=doc["timeframe"],
            account_ref=doc["account_ref"],
            mode=DeploymentMode(doc["mode"]),
            status=DeploymentStatus(doc["status"]),
            min_paper_trades=doc["min_paper_trades"],
            paper_trades_count=doc["paper_trades_count"],
            daily_realized_loss_usd=doc["daily_realized_loss_usd"].to_decimal(),
            daily_loss_date=doc["daily_loss_date"],
            open_positions=tuple(
                ExpectedPositionView(
                    position_ticket=p["position_ticket"],
                    symbol=p["symbol"],
                    side=p["side"],
                    volume_lots=p["volume_lots"].to_decimal(),
                    entry_price=p["entry_price"].to_decimal(),
                    sl=_dec(p.get("sl")),
                    tp=_dec(p.get("tp")),
                )
                for p in doc.get("open_positions", [])
            ),
            pending_commands=tuple(
                PendingCommandRef(
                    command_id=pc["command_id"],
                    broker_command_id=pc["broker_command_id"],
                    symbol=pc["symbol"],
                    side=pc["side"],
                    volume_lots=pc["volume_lots"].to_decimal(),
                    sl=_dec(pc.get("sl")),
                    tp=_dec(pc.get("tp")),
                )
                for pc in doc.get("pending_commands", [])
            ),
            active_mandate_id=doc.get("active_mandate_id"),
            has_unresolved_mismatch=doc.get("has_unresolved_mismatch", False),
            last_bar_time=doc.get("last_bar_time"),
            last_error=doc.get("last_error"),
            circuit_breaker=CircuitBreaker(
                failure_count=cb.get("failure_count", 0),
                threshold=cb.get("threshold", 3),
                opened_until=cb.get("opened_until"),
            ),
            created_at=doc.get("created_at"),
            updated_at=doc.get("updated_at"),
        )
