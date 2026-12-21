"""MongoDB ExecutionStore: deployments, frozen mandates, hash-chained events, kill switches."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel

from execution_service.domain.circuit_breaker import CircuitBreaker
from execution_service.domain.deployment import (
    DemoMandate,
    Deployment,
    DeploymentMode,
    DeploymentStatus,
    PendingSettlement,
)
from execution_service.domain.disclaimer import DisclaimerAcceptance
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import GENESIS_HASH, SessionRecord, build_session_record
from execution_service.domain.mandate import Mandate
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.position_manager import PositionManagementState
from execution_service.domain.reconcile import ExpectedPositionView
from execution_service.domain.sizing import ExecutionGuards, RiskConfig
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
        self._disclaimer_acceptances = db["disclaimer_acceptances"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._deployments,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("created_at", DESCENDING)],
                    name="user_created_idx",
                ),
                IndexModel(
                    [("status", ASCENDING)],
                    name="status_idx",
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
        await ensure_indexes(
            self._disclaimer_acceptances,
            [
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("deployment_id", ASCENDING),
                        ("accepted_at", DESCENDING),
                    ],
                    name="user_dep_accepted_idx",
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

    async def list_active_deployments(self) -> list[Deployment]:
        cursor = self._deployments.find(
            {
                "status": {
                    "$in": [
                        DeploymentStatus.DEMO_RUNNING.value,
                        DeploymentStatus.LIVE_RUNNING.value,
                    ]
                }
            }
        )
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

    async def save_disclaimer_acceptance(self, acceptance: DisclaimerAcceptance) -> None:
        # Insert-only immutable legal evidence record.
        await self._disclaimer_acceptances.insert_one(
            {
                "_id": acceptance.id,
                "user_id": acceptance.user_id,
                "deployment_id": acceptance.deployment_id,
                "disclaimer_version": acceptance.disclaimer_version,
                "disclaimer_sha256": acceptance.disclaimer_sha256,
                "accepted_clauses": list(acceptance.accepted_clauses),
                "acknowledged_account_ref": acceptance.acknowledged_account_ref,
                "consent_phrase": acceptance.consent_phrase,
                "accepted_at": acceptance.accepted_at,
            }
        )

    async def list_disclaimer_acceptances(
        self, user_id: str, deployment_id: str
    ) -> list[DisclaimerAcceptance]:
        cursor = self._disclaimer_acceptances.find(
            {"user_id": user_id, "deployment_id": deployment_id}
        ).sort("accepted_at", DESCENDING)
        return [
            DisclaimerAcceptance(
                id=doc["_id"],
                user_id=doc["user_id"],
                deployment_id=doc["deployment_id"],
                disclaimer_version=doc["disclaimer_version"],
                disclaimer_sha256=doc["disclaimer_sha256"],
                accepted_clauses=tuple(doc["accepted_clauses"]),
                acknowledged_account_ref=doc["acknowledged_account_ref"],
                consent_phrase=doc["consent_phrase"],
                accepted_at=doc["accepted_at"],
            )
            async for doc in cursor
        ]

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
            "canonical_symbol": dep.effective_canonical_symbol,
            "broker_symbol": dep.effective_broker_symbol,
            "magic_number": dep.magic_number,
            "timeframe": dep.timeframe,
            "account_ref": dep.account_ref,
            "mode": dep.mode.value,
            "status": dep.status.value,
            "min_paper_trades": dep.min_paper_trades,
            "paper_trades_count": dep.paper_trades_count,
            "sim_paper_trades_count": dep.sim_paper_trades_count,
            "consecutive_losses": dep.consecutive_losses,
            "daily_realized_loss_usd": Decimal128(dep.daily_realized_loss_usd),
            "daily_loss_date": dep.daily_loss_date,
            "baseline_backtest_run_id": dep.baseline_backtest_run_id,
            "required_warmup_bars": dep.required_warmup_bars,
            "required_htf_timeframes": list(dep.required_htf_timeframes),
            "allow_min_lot_floor_override": dep.allow_min_lot_floor_override,
            "risk_config": (
                None
                if dep.risk_config is None
                else {
                    "sl_mode": dep.risk_config.sl_mode,
                    "sl_atr_mult": _d128(dep.risk_config.sl_atr_mult),
                    "sl_pips": _d128(dep.risk_config.sl_pips),
                    "tp_mode": dep.risk_config.tp_mode,
                    "target_rr": _d128(dep.risk_config.target_rr),
                    "tp_atr_mult": _d128(dep.risk_config.tp_atr_mult),
                    "tp_pips": _d128(dep.risk_config.tp_pips),
                    "sizing_mode": dep.risk_config.sizing_mode,
                    "fixed_lots": _d128(dep.risk_config.fixed_lots),
                    "risk_pct": _d128(dep.risk_config.risk_pct),
                    "risk_usd": _d128(dep.risk_config.risk_usd),
                    "be_trigger_r": _d128(dep.risk_config.be_trigger_r),
                    "be_offset_pips": Decimal128(dep.risk_config.be_offset_pips),
                    "trail_mode": dep.risk_config.trail_mode,
                    "trail_atr_mult": _d128(dep.risk_config.trail_atr_mult),
                    "trail_r_mult": _d128(dep.risk_config.trail_r_mult),
                }
            ),
            "execution_guards": (
                None
                if dep.execution_guards is None
                else {
                    "session_start_utc": dep.execution_guards.session_start_utc,
                    "session_end_utc": dep.execution_guards.session_end_utc,
                    "max_spread_pips": _d128(dep.execution_guards.max_spread_pips),
                    "max_spread_to_sl_ratio": Decimal128(
                        dep.execution_guards.max_spread_to_sl_ratio
                    ),
                }
            ),
            "demo_mandate": (
                None
                if dep.demo_mandate is None
                else {
                    "max_daily_loss_usd": Decimal128(dep.demo_mandate.max_daily_loss_usd),
                    "max_position_lots": Decimal128(dep.demo_mandate.max_position_lots),
                    "max_open_positions": dep.demo_mandate.max_open_positions,
                    "max_consecutive_losses": dep.demo_mandate.max_consecutive_losses,
                    "auto_pause_on_breach": dep.demo_mandate.auto_pause_on_breach,
                    "allow_min_lot_floor_override": dep.demo_mandate.allow_min_lot_floor_override,
                }
            ),
            "position_states": [
                {
                    "deployment_id": ps.deployment_id,
                    "position_ticket": ps.position_ticket,
                    "symbol": ps.symbol,
                    "side": ps.side,
                    "entry_price": Decimal128(ps.entry_price),
                    "initial_sl": _d128(ps.initial_sl),
                    "initial_risk_dist": _d128(ps.initial_risk_dist),
                    "current_sl": _d128(ps.current_sl),
                    "current_tp": _d128(ps.current_tp),
                    "be_triggered": ps.be_triggered,
                    "be_triggered_at": ps.be_triggered_at,
                    "last_modify_command_id": ps.last_modify_command_id,
                    "tick_value": _d128(ps.tick_value),
                    "tick_size": _d128(ps.tick_size),
                    "updated_at": ps.updated_at,
                }
                for ps in dep.position_states
            ],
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
                    "action": pc.action,
                    "position_ticket": pc.position_ticket,
                }
                for pc in dep.pending_commands
            ],
            "active_mandate_id": dep.active_mandate_id,
            "has_unresolved_mismatch": dep.has_unresolved_mismatch,
            "last_bar_time": dep.last_bar_time,
            "last_evaluated_bar_time": dep.last_evaluated_bar_time,
            "last_managed_at": dep.last_managed_at,
            "runner_error": dep.runner_error,
            "last_error": dep.last_error,
            "circuit_breaker": {
                "failure_count": dep.circuit_breaker.failure_count,
                "threshold": dep.circuit_breaker.threshold,
                "opened_until": dep.circuit_breaker.opened_until,
            },
            "source_demo_account_ref": dep.source_demo_account_ref,
            "requires_manual_resume": dep.requires_manual_resume,
            "live_disclaimer_version": dep.live_disclaimer_version,
            "live_disclaimer_accepted_at": dep.live_disclaimer_accepted_at,
            "live_max_consecutive_losses": dep.live_max_consecutive_losses,
            "pending_settlements": [
                {
                    "position_ticket": s.position_ticket,
                    "initial_sl": _d128(s.initial_sl),
                    "initial_risk_dist": _d128(s.initial_risk_dist),
                    "entry_price": Decimal128(s.entry_price),
                    "volume_lots": Decimal128(s.volume_lots),
                    "tick_value": _d128(s.tick_value),
                    "tick_size": _d128(s.tick_size),
                    "side": s.side,
                    "symbol": s.symbol,
                    "closed_detected_at": s.closed_detected_at,
                }
                for s in dep.pending_settlements
            ],
            "settled_position_tickets": list(dep.settled_position_tickets),
            "created_at": dep.created_at,
            "updated_at": dep.updated_at,
        }

    @staticmethod
    def _dep_from_doc(doc: dict[str, Any]) -> Deployment:
        cb = doc.get("circuit_breaker") or {}
        rc_raw = doc.get("risk_config")
        eg_raw = doc.get("execution_guards")
        dm_raw = doc.get("demo_mandate")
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
            canonical_symbol=doc.get("canonical_symbol", doc["symbol"]),
            broker_symbol=doc.get("broker_symbol", doc["symbol"]),
            magic_number=int(doc.get("magic_number", 3001)),
            timeframe=doc["timeframe"],
            account_ref=doc["account_ref"],
            mode=DeploymentMode(doc["mode"]),
            status=DeploymentStatus(doc["status"]),
            min_paper_trades=doc["min_paper_trades"],
            paper_trades_count=doc["paper_trades_count"],
            sim_paper_trades_count=int(doc.get("sim_paper_trades_count", 0)),
            consecutive_losses=int(doc.get("consecutive_losses", 0)),
            daily_realized_loss_usd=doc["daily_realized_loss_usd"].to_decimal(),
            daily_loss_date=doc["daily_loss_date"],
            baseline_backtest_run_id=doc.get("baseline_backtest_run_id"),
            required_warmup_bars=int(doc.get("required_warmup_bars", 25)),
            required_htf_timeframes=tuple(doc.get("required_htf_timeframes", ())),
            allow_min_lot_floor_override=bool(doc.get("allow_min_lot_floor_override", False)),
            risk_config=(
                None
                if rc_raw is None
                else RiskConfig(
                    sl_mode=rc_raw.get("sl_mode", "atr_multiple"),
                    sl_atr_mult=_dec(rc_raw.get("sl_atr_mult")),
                    sl_pips=_dec(rc_raw.get("sl_pips")),
                    tp_mode=rc_raw.get("tp_mode", "rr_multiple"),
                    target_rr=_dec(rc_raw.get("target_rr")),
                    tp_atr_mult=_dec(rc_raw.get("tp_atr_mult")),
                    tp_pips=_dec(rc_raw.get("tp_pips")),
                    sizing_mode=rc_raw.get("sizing_mode", "fixed_lots"),
                    fixed_lots=_dec(rc_raw.get("fixed_lots")),
                    risk_pct=_dec(rc_raw.get("risk_pct")),
                    risk_usd=_dec(rc_raw.get("risk_usd")),
                    be_trigger_r=_dec(rc_raw.get("be_trigger_r")),
                    be_offset_pips=_dec(rc_raw.get("be_offset_pips")) or Decimal("0"),
                    trail_mode=rc_raw.get("trail_mode", "none"),
                    trail_atr_mult=_dec(rc_raw.get("trail_atr_mult")),
                    trail_r_mult=_dec(rc_raw.get("trail_r_mult")),
                )
            ),
            execution_guards=(
                None
                if eg_raw is None
                else ExecutionGuards(
                    session_start_utc=eg_raw.get("session_start_utc"),
                    session_end_utc=eg_raw.get("session_end_utc"),
                    max_spread_pips=_dec(eg_raw.get("max_spread_pips")),
                    max_spread_to_sl_ratio=(
                        _dec(eg_raw.get("max_spread_to_sl_ratio")) or Decimal("0.15")
                    ),
                )
            ),
            demo_mandate=(
                None
                if dm_raw is None
                else DemoMandate(
                    max_daily_loss_usd=dm_raw["max_daily_loss_usd"].to_decimal(),
                    max_position_lots=dm_raw["max_position_lots"].to_decimal(),
                    max_open_positions=int(dm_raw["max_open_positions"]),
                    max_consecutive_losses=int(dm_raw["max_consecutive_losses"]),
                    auto_pause_on_breach=bool(dm_raw.get("auto_pause_on_breach", True)),
                    allow_min_lot_floor_override=bool(
                        dm_raw.get("allow_min_lot_floor_override", False)
                    ),
                )
            ),
            position_states=tuple(
                PositionManagementState(
                    deployment_id=ps["deployment_id"],
                    position_ticket=int(ps["position_ticket"]),
                    symbol=ps["symbol"],
                    side=ps["side"],
                    entry_price=ps["entry_price"].to_decimal(),
                    initial_sl=_dec(ps.get("initial_sl")),
                    initial_risk_dist=_dec(ps.get("initial_risk_dist")),
                    current_sl=_dec(ps.get("current_sl")),
                    current_tp=_dec(ps.get("current_tp")),
                    be_triggered=bool(ps.get("be_triggered", False)),
                    be_triggered_at=ps.get("be_triggered_at"),
                    last_modify_command_id=ps.get("last_modify_command_id"),
                    tick_value=_dec(ps.get("tick_value")),
                    tick_size=_dec(ps.get("tick_size")),
                    updated_at=ps.get("updated_at"),
                )
                for ps in doc.get("position_states", [])
            ),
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
                    action=pc.get("action", "OPEN_MARKET"),
                    position_ticket=pc.get("position_ticket"),
                )
                for pc in doc.get("pending_commands", [])
            ),
            active_mandate_id=doc.get("active_mandate_id"),
            has_unresolved_mismatch=doc.get("has_unresolved_mismatch", False),
            last_bar_time=doc.get("last_bar_time"),
            last_evaluated_bar_time=doc.get("last_evaluated_bar_time"),
            last_managed_at=doc.get("last_managed_at"),
            runner_error=doc.get("runner_error"),
            last_error=doc.get("last_error"),
            circuit_breaker=CircuitBreaker(
                failure_count=cb.get("failure_count", 0),
                threshold=cb.get("threshold", 3),
                opened_until=cb.get("opened_until"),
            ),
            source_demo_account_ref=doc.get("source_demo_account_ref"),
            requires_manual_resume=bool(doc.get("requires_manual_resume", False)),
            live_disclaimer_version=doc.get("live_disclaimer_version"),
            live_disclaimer_accepted_at=doc.get("live_disclaimer_accepted_at"),
            live_max_consecutive_losses=doc.get("live_max_consecutive_losses"),
            pending_settlements=tuple(
                PendingSettlement(
                    position_ticket=int(s["position_ticket"]),
                    initial_sl=_dec(s.get("initial_sl")),
                    initial_risk_dist=_dec(s.get("initial_risk_dist")),
                    entry_price=s["entry_price"].to_decimal(),
                    volume_lots=s["volume_lots"].to_decimal(),
                    tick_value=_dec(s.get("tick_value")),
                    tick_size=_dec(s.get("tick_size")),
                    side=s.get("side", "BUY"),
                    symbol=s.get("symbol", ""),
                    closed_detected_at=s.get("closed_detected_at"),
                )
                for s in doc.get("pending_settlements", [])
            ),
            settled_position_tickets=tuple(doc.get("settled_position_tickets", ())),
            created_at=doc.get("created_at"),
            updated_at=doc.get("updated_at"),
        )
