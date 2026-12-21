"""HTTP schemas for the execution coordinator service."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from execution_service.application.use_cases.coordinator import StepResult
from execution_service.domain.capabilities import BrokerCapabilities
from execution_service.domain.deployment import DemoMandate, Deployment, PendingSettlement
from execution_service.domain.disclaimer import (
    DisclaimerAcceptanceInput,
    DisclaimerClause,
    LiveRiskDisclaimer,
)
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import SessionRecord
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.parity import ActualDemoMetrics, BaselineMetrics, ParityDriftReport
from execution_service.domain.position_manager import PositionManagementState
from execution_service.domain.preflight import LivePreflightReport, PreflightCheck, PreflightReport
from execution_service.domain.reconcile import BookMismatch, ExpectedPositionView
from execution_service.domain.risk_guard import ClampEvent
from execution_service.domain.sizing import ExecutionGuards, RiskConfig


def _d_opt(val: float | None) -> Decimal | None:
    return None if val is None else Decimal(str(val))


def _f_opt(val: Decimal | None) -> float | None:
    return None if val is None else float(val)


class RiskConfigSchema(BaseModel):
    sl_mode: Literal["atr_multiple", "pips"] = "atr_multiple"
    sl_atr_mult: float | None = Field(default=None, gt=0)
    sl_pips: float | None = Field(default=None, gt=0)
    tp_mode: Literal["rr_multiple", "atr_multiple", "pips"] = "rr_multiple"
    target_rr: float | None = Field(default=None, gt=0)
    tp_atr_mult: float | None = Field(default=None, gt=0)
    tp_pips: float | None = Field(default=None, gt=0)
    sizing_mode: Literal["fixed_lots", "risk_pct_equity", "risk_usd_fixed"] = "fixed_lots"
    fixed_lots: float | None = Field(default=None, gt=0)
    risk_pct: float | None = Field(default=None, gt=0, le=100)
    risk_usd: float | None = Field(default=None, gt=0)
    be_trigger_r: float | None = Field(default=None, gt=0)
    be_offset_pips: float = Field(default=0.0, ge=0)
    trail_mode: Literal["none", "atr", "r_multiple"] = "none"
    trail_atr_mult: float | None = Field(default=None, gt=0)
    trail_r_mult: float | None = Field(default=None, gt=0)

    def to_domain(self) -> RiskConfig:
        sl_atr = _d_opt(self.sl_atr_mult)
        if self.sl_mode == "atr_multiple" and sl_atr is None:
            sl_atr = Decimal("1.5")
        target_rr = _d_opt(self.target_rr)
        if self.tp_mode == "rr_multiple" and target_rr is None:
            target_rr = Decimal("2.0")
        fixed_lots = _d_opt(self.fixed_lots)
        if self.sizing_mode == "fixed_lots" and fixed_lots is None:
            fixed_lots = Decimal("0.10")
        return RiskConfig(
            sl_mode=self.sl_mode,
            sl_atr_mult=sl_atr,
            sl_pips=_d_opt(self.sl_pips),
            tp_mode=self.tp_mode,
            target_rr=target_rr,
            tp_atr_mult=_d_opt(self.tp_atr_mult),
            tp_pips=_d_opt(self.tp_pips),
            sizing_mode=self.sizing_mode,
            fixed_lots=fixed_lots,
            risk_pct=_d_opt(self.risk_pct),
            risk_usd=_d_opt(self.risk_usd),
            be_trigger_r=_d_opt(self.be_trigger_r),
            be_offset_pips=Decimal(str(self.be_offset_pips)),
            trail_mode=self.trail_mode,
            trail_atr_mult=_d_opt(self.trail_atr_mult),
            trail_r_mult=_d_opt(self.trail_r_mult),
        )

    @classmethod
    def from_domain(cls, rc: RiskConfig) -> RiskConfigSchema:
        return cls(
            sl_mode=rc.sl_mode,
            sl_atr_mult=_f_opt(rc.sl_atr_mult),
            sl_pips=_f_opt(rc.sl_pips),
            tp_mode=rc.tp_mode,
            target_rr=_f_opt(rc.target_rr),
            tp_atr_mult=_f_opt(rc.tp_atr_mult),
            tp_pips=_f_opt(rc.tp_pips),
            sizing_mode=rc.sizing_mode,
            fixed_lots=_f_opt(rc.fixed_lots),
            risk_pct=_f_opt(rc.risk_pct),
            risk_usd=_f_opt(rc.risk_usd),
            be_trigger_r=_f_opt(rc.be_trigger_r),
            be_offset_pips=float(rc.be_offset_pips),
            trail_mode=rc.trail_mode,
            trail_atr_mult=_f_opt(rc.trail_atr_mult),
            trail_r_mult=_f_opt(rc.trail_r_mult),
        )


class ExecutionGuardsSchema(BaseModel):
    session_start_utc: int | None = Field(default=None, ge=0, le=23)
    session_end_utc: int | None = Field(default=None, ge=0, le=23)
    max_spread_pips: float | None = Field(default=None, gt=0)
    max_spread_to_sl_ratio: float = Field(default=0.15, gt=0, le=0.25)

    def to_domain(self) -> ExecutionGuards:
        return ExecutionGuards(
            session_start_utc=self.session_start_utc,
            session_end_utc=self.session_end_utc,
            max_spread_pips=_d_opt(self.max_spread_pips),
            max_spread_to_sl_ratio=Decimal(str(self.max_spread_to_sl_ratio)),
        )

    @classmethod
    def from_domain(cls, g: ExecutionGuards) -> ExecutionGuardsSchema:
        return cls(
            session_start_utc=g.session_start_utc,
            session_end_utc=g.session_end_utc,
            max_spread_pips=_f_opt(g.max_spread_pips),
            max_spread_to_sl_ratio=float(g.max_spread_to_sl_ratio),
        )


class DemoMandateOut(BaseModel):
    max_daily_loss_usd: float
    max_position_lots: float
    max_open_positions: int
    max_consecutive_losses: int
    auto_pause_on_breach: bool
    allow_min_lot_floor_override: bool

    @classmethod
    def from_domain(cls, m: DemoMandate) -> DemoMandateOut:
        return cls(
            max_daily_loss_usd=float(m.max_daily_loss_usd),
            max_position_lots=float(m.max_position_lots),
            max_open_positions=m.max_open_positions,
            max_consecutive_losses=m.max_consecutive_losses,
            auto_pause_on_breach=m.auto_pause_on_breach,
            allow_min_lot_floor_override=m.allow_min_lot_floor_override,
        )


class PositionStateOut(BaseModel):
    position_ticket: int
    symbol: str
    side: str
    entry_price: float
    initial_sl: float | None
    initial_risk_dist: float | None
    current_sl: float | None
    current_tp: float | None
    be_triggered: bool
    be_triggered_at: datetime | None
    last_modify_command_id: str | None

    @classmethod
    def from_domain(cls, ps: PositionManagementState) -> PositionStateOut:
        return cls(
            position_ticket=ps.position_ticket,
            symbol=ps.symbol,
            side=ps.side,
            entry_price=float(ps.entry_price),
            initial_sl=_f_opt(ps.initial_sl),
            initial_risk_dist=_f_opt(ps.initial_risk_dist),
            current_sl=_f_opt(ps.current_sl),
            current_tp=_f_opt(ps.current_tp),
            be_triggered=ps.be_triggered,
            be_triggered_at=ps.be_triggered_at,
            last_modify_command_id=ps.last_modify_command_id,
        )


class CreateDeploymentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    strategy_id: str = Field(min_length=1, max_length=128)
    strategy_version_id: str | None = Field(default=None, max_length=128)
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field(min_length=2, max_length=16)
    account_ref: str = Field(min_length=3, max_length=128)
    min_paper_trades: int | None = Field(default=None, ge=0, le=1000)
    mode_target: Literal["sim_paper", "broker_demo", "paper"] | None = None
    broker_symbol: str | None = Field(default=None, max_length=32)
    baseline_backtest_run_id: str | None = Field(default=None, max_length=128)
    risk_config: RiskConfigSchema | None = None
    execution_guards: ExecutionGuardsSchema | None = None
    allow_min_lot_floor_override: bool = False


class CreateDeploymentFromBacktestIn(BaseModel):
    account_ref: str = Field(min_length=3, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    broker_symbol: str | None = Field(default=None, max_length=32)
    min_paper_trades: int = Field(default=20, ge=0, le=1000)
    allow_min_lot_floor_override: bool = False


class StartBrokerDemoIn(BaseModel):
    max_daily_loss_usd: Decimal = Field(gt=0)
    max_position_lots: Decimal = Field(gt=0)
    max_open_positions: int = Field(ge=1, le=50)
    max_consecutive_losses: int = Field(ge=1, le=100)
    auto_pause_on_breach: bool = True
    allow_min_lot_floor_override: bool = False


class DisclaimerClauseOut(BaseModel):
    key: str
    label_en: str
    label_es: str

    @classmethod
    def from_domain(cls, c: DisclaimerClause) -> DisclaimerClauseOut:
        return cls(key=c.key, label_en=c.label_en, label_es=c.label_es)


class LiveDisclaimerOut(BaseModel):
    version: str
    sha256: str
    title_en: str
    title_es: str
    body_en: str
    body_es: str
    required_clauses: list[DisclaimerClauseOut]

    @classmethod
    def from_domain(cls, d: LiveRiskDisclaimer) -> LiveDisclaimerOut:
        return cls(
            version=d.version,
            sha256=d.sha256,
            title_en=d.title_en,
            title_es=d.title_es,
            body_en=d.body_en,
            body_es=d.body_es,
            required_clauses=[DisclaimerClauseOut.from_domain(c) for c in d.required_clauses],
        )


class DisclaimerAcceptanceIn(BaseModel):
    disclaimer_version: str = Field(min_length=1, max_length=64)
    disclaimer_sha256: str = Field(min_length=1, max_length=128)
    accepted_clauses: list[str] = Field(default_factory=list, max_length=20)
    acknowledged_account_ref: str = Field(min_length=1, max_length=128)

    def to_domain(self) -> DisclaimerAcceptanceInput:
        return DisclaimerAcceptanceInput(
            disclaimer_version=self.disclaimer_version,
            disclaimer_sha256=self.disclaimer_sha256,
            accepted_clauses=tuple(self.accepted_clauses),
            acknowledged_account_ref=self.acknowledged_account_ref,
        )


class PromoteLiveIn(BaseModel):
    expected_trade_mode: Literal["demo", "contest", "real"] = "demo"
    max_daily_loss_usd: Decimal = Field(gt=0)
    max_position_lots: Decimal = Field(gt=0)
    max_open_positions: int = Field(ge=1, le=50)
    allowed_symbols: list[str] = Field(min_length=1, max_length=50)
    expires_at: AwareDatetime
    consent_phrase: str = Field(min_length=4, max_length=128)
    target_account_ref: str | None = Field(default=None, min_length=1, max_length=128)
    target_broker_symbol: str | None = Field(default=None, min_length=1, max_length=32)
    max_consecutive_losses: int = Field(default=5, ge=1, le=50)
    allow_min_lot_floor_override: bool = False
    disclaimer_acceptance: DisclaimerAcceptanceIn | None = None


class PendingSettlementOut(BaseModel):
    position_ticket: int
    initial_sl: float | None = None
    initial_risk_dist: float | None = None
    entry_price: float
    volume_lots: float
    side: str
    symbol: str
    closed_detected_at: datetime | None = None

    @classmethod
    def from_domain(cls, s: PendingSettlement) -> PendingSettlementOut:
        return cls(
            position_ticket=s.position_ticket,
            initial_sl=_f_opt(s.initial_sl),
            initial_risk_dist=_f_opt(s.initial_risk_dist),
            entry_price=float(s.entry_price),
            volume_lots=float(s.volume_lots),
            side=s.side,
            symbol=s.symbol,
            closed_detected_at=s.closed_detected_at,
        )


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
    action: str = "OPEN_MARKET"
    position_ticket: int | None = None

    @classmethod
    def from_domain(cls, pc: PendingCommandRef) -> PendingCommandOut:
        return cls(
            command_id=pc.command_id,
            broker_command_id=pc.broker_command_id,
            symbol=pc.symbol,
            side=pc.side,
            volume_lots=float(pc.volume_lots),
            action=pc.action,
            position_ticket=pc.position_ticket,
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
    canonical_symbol: str
    broker_symbol: str
    magic_number: int
    timeframe: str
    account_ref: str
    mode: str
    status: str
    min_paper_trades: int
    paper_trades_count: int
    sim_paper_trades_count: int
    consecutive_losses: int
    daily_realized_loss_usd: float
    baseline_backtest_run_id: str | None = None
    risk_config: RiskConfigSchema | None = None
    execution_guards: ExecutionGuardsSchema | None = None
    required_warmup_bars: int = 25
    required_htf_timeframes: list[str] = Field(default_factory=list)
    allow_min_lot_floor_override: bool = False
    demo_mandate: DemoMandateOut | None = None
    position_states: list[PositionStateOut] = Field(default_factory=list)
    open_positions: list[OpenPositionOut]
    pending_commands: list[PendingCommandOut]
    active_mandate_id: str | None
    has_unresolved_mismatch: bool
    last_bar_time: datetime | None
    last_evaluated_bar_time: datetime | None = None
    last_managed_at: datetime | None = None
    runner_error: str | None = None
    last_error: str | None
    source_demo_account_ref: str | None = None
    requires_manual_resume: bool = False
    live_disclaimer_version: str | None = None
    live_disclaimer_accepted_at: datetime | None = None
    live_max_consecutive_losses: int | None = None
    pending_settlements: list[PendingSettlementOut] = Field(default_factory=list)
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
            canonical_symbol=d.effective_canonical_symbol,
            broker_symbol=d.effective_broker_symbol,
            magic_number=d.magic_number,
            timeframe=d.timeframe,
            account_ref=d.account_ref,
            mode=d.mode.value,
            status=d.status.value,
            min_paper_trades=d.min_paper_trades,
            paper_trades_count=d.paper_trades_count,
            sim_paper_trades_count=d.sim_paper_trades_count,
            consecutive_losses=d.consecutive_losses,
            daily_realized_loss_usd=float(d.daily_realized_loss_usd),
            baseline_backtest_run_id=d.baseline_backtest_run_id,
            risk_config=(
                None if d.risk_config is None else RiskConfigSchema.from_domain(d.risk_config)
            ),
            execution_guards=(
                None
                if d.execution_guards is None
                else ExecutionGuardsSchema.from_domain(d.execution_guards)
            ),
            required_warmup_bars=d.required_warmup_bars,
            required_htf_timeframes=list(d.required_htf_timeframes),
            allow_min_lot_floor_override=d.allow_min_lot_floor_override,
            demo_mandate=(
                None if d.demo_mandate is None else DemoMandateOut.from_domain(d.demo_mandate)
            ),
            position_states=[PositionStateOut.from_domain(ps) for ps in d.position_states],
            open_positions=[OpenPositionOut.from_domain(p) for p in d.open_positions],
            pending_commands=[PendingCommandOut.from_domain(c) for c in d.pending_commands],
            active_mandate_id=d.active_mandate_id,
            has_unresolved_mismatch=d.has_unresolved_mismatch,
            last_bar_time=d.last_bar_time,
            last_evaluated_bar_time=d.last_evaluated_bar_time,
            last_managed_at=d.last_managed_at,
            runner_error=d.runner_error,
            last_error=d.last_error,
            source_demo_account_ref=d.source_demo_account_ref,
            requires_manual_resume=d.requires_manual_resume,
            live_disclaimer_version=d.live_disclaimer_version,
            live_disclaimer_accepted_at=d.live_disclaimer_accepted_at,
            live_max_consecutive_losses=d.live_max_consecutive_losses,
            pending_settlements=[
                PendingSettlementOut.from_domain(s) for s in d.pending_settlements
            ],
            created_at=d.created_at,
            updated_at=d.updated_at,
        )


class DeploymentEnvelope(BaseModel):
    deployment: DeploymentOut


class PreflightCheckOut(BaseModel):
    key: str
    passed: bool
    reason: str
    detail: str | None = None

    @classmethod
    def from_domain(cls, c: PreflightCheck) -> PreflightCheckOut:
        return cls(key=c.key, passed=c.passed, reason=c.reason, detail=c.detail)


class PreflightOut(BaseModel):
    deployment_id: str
    ready: bool
    required_warmup_bars: int
    available_bars: int
    blocking_reasons: list[str]
    checks: dict[str, PreflightCheckOut]

    @classmethod
    def from_domain(cls, r: PreflightReport) -> PreflightOut:
        return cls(
            deployment_id=r.deployment_id,
            ready=r.ready,
            required_warmup_bars=r.required_warmup_bars,
            available_bars=r.available_bars,
            blocking_reasons=list(r.blocking_reasons),
            checks={k: PreflightCheckOut.from_domain(v) for k, v in r.checks.items()},
        )


class LivePreflightCheckOut(BaseModel):
    key: str
    label: str
    passed: bool
    reason: str
    detail: str | None = None

    @classmethod
    def from_domain(cls, c: PreflightCheck) -> LivePreflightCheckOut:
        return cls(
            key=c.key,
            label=c.label,
            passed=c.passed,
            reason=c.reason,
            detail=c.detail,
        )


class LivePreflightOut(BaseModel):
    deployment_id: str
    target_account_ref: str
    target_broker_symbol: str
    ready: bool
    required_warmup_bars: int
    available_bars: int
    blocking_reasons: list[str]
    checks: list[LivePreflightCheckOut]

    @classmethod
    def from_domain(cls, r: LivePreflightReport) -> LivePreflightOut:
        return cls(
            deployment_id=r.deployment_id,
            target_account_ref=r.target_account_ref,
            target_broker_symbol=r.target_broker_symbol,
            ready=r.ready,
            required_warmup_bars=r.required_warmup_bars,
            available_bars=r.available_bars,
            blocking_reasons=list(r.blocking_reasons),
            checks=[LivePreflightCheckOut.from_domain(c) for c in r.checks],
        )


class SyncCandleJobOut(BaseModel):
    command_id: str
    broker_command_id: str
    symbol: str
    timeframe: str
    status: str


class SyncCandlesOut(BaseModel):
    deployment_id: str
    jobs: list[SyncCandleJobOut]


class FlattenOut(BaseModel):
    deployment: DeploymentOut
    command_id: str
    broker_command_id: str
    status: str


class BaselineMetricsOut(BaseModel):
    trades: int
    win_rate_pct: float
    avg_r: float
    expectancy_r: float
    profit_factor: float
    assumed_spread_points: float
    assumed_slippage_points: float
    return_pct: float
    max_drawdown_pct: float

    @classmethod
    def from_domain(cls, b: BaselineMetrics) -> BaselineMetricsOut:
        return cls(
            trades=b.trades,
            win_rate_pct=float(b.win_rate_pct),
            avg_r=float(b.avg_r),
            expectancy_r=float(b.expectancy_r),
            profit_factor=float(b.profit_factor),
            assumed_spread_points=float(b.assumed_spread_points),
            assumed_slippage_points=float(b.assumed_slippage_points),
            return_pct=float(b.return_pct),
            max_drawdown_pct=float(b.max_drawdown_pct),
        )


class ActualDemoMetricsOut(BaseModel):
    trades: int
    win_rate_pct: float
    avg_r: float
    expectancy_r: float
    profit_factor: float
    actual_avg_spread_points: float
    actual_avg_slippage_points: float
    fill_rate_pct: float
    net_pnl_usd: float

    @classmethod
    def from_domain(cls, a: ActualDemoMetrics) -> ActualDemoMetricsOut:
        return cls(
            trades=a.trades,
            win_rate_pct=float(a.win_rate_pct),
            avg_r=float(a.avg_r),
            expectancy_r=float(a.expectancy_r),
            profit_factor=float(a.profit_factor),
            actual_avg_spread_points=float(a.actual_avg_spread_points),
            actual_avg_slippage_points=float(a.actual_avg_slippage_points),
            fill_rate_pct=float(a.fill_rate_pct),
            net_pnl_usd=float(a.net_pnl_usd),
        )


class ParityDriftOut(BaseModel):
    deployment_id: str
    baseline_backtest_run_id: str | None
    status: Literal["in_sync", "mild_drift", "high_drift"]
    sufficient_sample: bool
    baseline: BaselineMetricsOut | None
    actual: ActualDemoMetricsOut
    reasons: list[str]
    unpriced_closures_count: int = 0

    @classmethod
    def from_domain(cls, p: ParityDriftReport) -> ParityDriftOut:
        return cls(
            deployment_id=p.deployment_id,
            baseline_backtest_run_id=p.baseline_backtest_run_id,
            status=p.status,
            sufficient_sample=p.sufficient_sample,
            baseline=None if p.baseline is None else BaselineMetricsOut.from_domain(p.baseline),
            actual=ActualDemoMetricsOut.from_domain(p.actual),
            reasons=list(p.reasons),
            unpriced_closures_count=p.unpriced_closures_count,
        )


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
