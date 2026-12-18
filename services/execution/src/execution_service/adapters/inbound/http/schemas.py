"""HTTP schemas for the execution coordinator service."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from execution_service.application.use_cases.coordinator import StepResult
from execution_service.domain.capabilities import BrokerCapabilities
from execution_service.domain.deployment import Deployment
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import SessionRecord
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.reconcile import BookMismatch, ExpectedPositionView
from execution_service.domain.risk_guard import ClampEvent


class CreateDeploymentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    strategy_id: str = Field(min_length=1, max_length=128)
    strategy_version_id: str | None = Field(default=None, max_length=128)
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=2, max_length=16)
    account_ref: str = Field(min_length=3, max_length=128)
    min_paper_trades: int = Field(default=10, ge=0, le=1000)


class PromoteLiveIn(BaseModel):
    expected_trade_mode: Literal["demo", "contest", "real"] = "demo"
    max_daily_loss_usd: Decimal = Field(gt=0)
    max_position_lots: Decimal = Field(gt=0)
    max_open_positions: int = Field(ge=1, le=50)
    allowed_symbols: list[str] = Field(min_length=1, max_length=50)
    expires_at: AwareDatetime
    consent_phrase: str = Field(min_length=4, max_length=128)


class KillSwitchIn(BaseModel):
    reason: str = Field(default="Emergency HALT", max_length=256)


class OpenPositionOut(BaseModel):
    position_ticket: int
    symbol: str
    side: str
    volume_lots: float
    entry_price: float
    sl: float | None
    tp: float | None

    @classmethod
    def from_domain(cls, p: ExpectedPositionView) -> OpenPositionOut:
        return cls(
            position_ticket=p.position_ticket,
            symbol=p.symbol,
            side=p.side,
            volume_lots=float(p.volume_lots),
            entry_price=float(p.entry_price),
            sl=None if p.sl is None else float(p.sl),
            tp=None if p.tp is None else float(p.tp),
        )


class PendingCommandOut(BaseModel):
    command_id: str
    broker_command_id: str
    symbol: str
    side: str
    volume_lots: float

    @classmethod
    def from_domain(cls, pc: PendingCommandRef) -> PendingCommandOut:
        return cls(
            command_id=pc.command_id,
            broker_command_id=pc.broker_command_id,
            symbol=pc.symbol,
            side=pc.side,
            volume_lots=float(pc.volume_lots),
        )


class DeploymentOut(BaseModel):
    id: str
    name: str
    strategy_id: str
    strategy_version_id: str
    template_key: str | None = None
    strategy_kind: str = "template"
    definition_sha256: str | None = None
    symbol: str
    timeframe: str
    account_ref: str
    mode: str
    status: str
    min_paper_trades: int
    paper_trades_count: int
    daily_realized_loss_usd: float
    open_positions: list[OpenPositionOut]
    pending_commands: list[PendingCommandOut]
    active_mandate_id: str | None
    has_unresolved_mismatch: bool
    last_bar_time: datetime | None
    last_error: str | None
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_domain(cls, d: Deployment) -> DeploymentOut:
        return cls(
            id=d.id,
            name=d.name,
            strategy_id=d.strategy_id,
            strategy_version_id=d.strategy_version_id,
            template_key=d.template_key,
            strategy_kind=d.strategy_kind,
            definition_sha256=d.definition_sha256,
            symbol=d.symbol,
            timeframe=d.timeframe,
            account_ref=d.account_ref,
            mode=d.mode.value,
            status=d.status.value,
            min_paper_trades=d.min_paper_trades,
            paper_trades_count=d.paper_trades_count,
            daily_realized_loss_usd=float(d.daily_realized_loss_usd),
            open_positions=[OpenPositionOut.from_domain(p) for p in d.open_positions],
            pending_commands=[PendingCommandOut.from_domain(c) for c in d.pending_commands],
            active_mandate_id=d.active_mandate_id,
            has_unresolved_mismatch=d.has_unresolved_mismatch,
            last_bar_time=d.last_bar_time,
            last_error=d.last_error,
            created_at=d.created_at,
            updated_at=d.updated_at,
        )


class DeploymentEnvelope(BaseModel):
    deployment: DeploymentOut


class ClampEventOut(BaseModel):
    field: str
    requested: str
    clamped: str
    reason: str

    @classmethod
    def from_domain(cls, cl: ClampEvent) -> ClampEventOut:
        return cls(field=cl.field, requested=cl.requested, clamped=cl.clamped, reason=cl.reason)


class BookMismatchOut(BaseModel):
    symbol: str
    position_ticket: int | None
    reason: str

    @classmethod
    def from_domain(cls, m: BookMismatch) -> BookMismatchOut:
        return cls(symbol=m.symbol, position_ticket=m.position_ticket, reason=m.reason)


class StepResultOut(BaseModel):
    deployment: DeploymentOut
    executed_orders: int
    clamps: list[ClampEventOut]
    mismatches: list[BookMismatchOut]

    @classmethod
    def from_domain(cls, res: StepResult) -> StepResultOut:
        return cls(
            deployment=DeploymentOut.from_domain(res.deployment),
            executed_orders=res.executed_orders,
            clamps=[ClampEventOut.from_domain(c) for c in res.clamps],
            mismatches=[BookMismatchOut.from_domain(m) for m in res.mismatches],
        )


class ReconcileOut(BaseModel):
    deployment: DeploymentOut
    mismatches: list[BookMismatchOut]
    ok: bool


class SessionRecordOut(BaseModel):
    id: str
    seq: int
    event_type: str
    payload: dict[str, Any]
    prev_hash: str
    record_hash: str
    created_at: datetime

    @classmethod
    def from_domain(cls, rec: SessionRecord) -> SessionRecordOut:
        return cls(
            id=rec.id,
            seq=rec.seq,
            event_type=rec.event_type,
            payload=rec.payload,
            prev_hash=rec.prev_hash,
            record_hash=rec.record_hash,
            created_at=rec.created_at,
        )


class DeploymentEventsOut(BaseModel):
    items: list[SessionRecordOut]
    chain_valid: bool


class KillSwitchOut(BaseModel):
    active: bool
    reason: str
    activated_at: datetime | None
    updated_at: datetime
    halted_deployments: int | None = None

    @classmethod
    def from_domain(cls, ks: KillSwitchState, halted_count: int | None = None) -> KillSwitchOut:
        return cls(
            active=ks.active,
            reason=ks.reason,
            activated_at=ks.activated_at,
            updated_at=ks.updated_at,
            halted_deployments=halted_count,
        )


class CapabilitiesOut(BaseModel):
    broker: str
    hedging_mode: bool
    close_by_ticket_required: bool
    market: bool
    limit: bool
    stop: bool
    bracket: bool
    oco: bool
    trailing: bool

    @classmethod
    def from_domain(cls, cap: BrokerCapabilities) -> CapabilitiesOut:
        return cls(**cap.__dict__)
