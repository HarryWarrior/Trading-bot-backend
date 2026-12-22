"""Bot deployment aggregate enforcing SimPaper / BrokerDemo -> Promotion Gate -> Live lifecycle."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from execution_service.domain.circuit_breaker import CircuitBreaker
from execution_service.domain.errors import (
    DeploymentConflict,
    InvalidExecutionRequest,
    PromotionGateRejected,
)
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.position_manager import PositionManagementState
from execution_service.domain.reconcile import ExpectedPositionView
from execution_service.domain.sizing import ExecutionGuards, RiskConfig


class DeploymentMode(StrEnum):
    PAPER = "paper"
    SIM_PAPER = "sim_paper"
    BROKER_DEMO = "broker_demo"
    LIVE = "live"

    @property
    def is_sim_paper(self) -> bool:
        return self in (DeploymentMode.PAPER, DeploymentMode.SIM_PAPER)


class DeploymentStatus(StrEnum):
    DRAFT = "draft"
    PAPER_RUNNING = "paper_running"
    DEMO_RUNNING = "demo_running"
    PAUSED = "paused"
    LIVE_RUNNING = "live_running"
    RECONCILING = "reconciling"
    HALTED = "halted"


@dataclass(frozen=True)
class DemoMandate:
    max_daily_loss_usd: Decimal
    max_position_lots: Decimal
    max_open_positions: int
    max_consecutive_losses: int
    auto_pause_on_breach: bool = True
    allow_min_lot_floor_override: bool = False


@dataclass(frozen=True)
class PendingSettlement:
    """Entry snapshot retained until journal returns the closed MT5 trade for real PnL/R."""

    position_ticket: int
    initial_sl: Decimal | None = None
    initial_risk_dist: Decimal | None = None
    entry_price: Decimal = Decimal("0")
    volume_lots: Decimal = Decimal("0")
    tick_value: Decimal | None = None
    tick_size: Decimal | None = None
    side: str = "BUY"
    symbol: str = ""
    closed_detected_at: datetime | None = None


def compute_magic_number(deployment_id: str) -> int:
    """Deterministic MT5 magic number in [200000, 999999] per deployment ID."""
    digest = hashlib.sha256(deployment_id.encode("utf-8")).hexdigest()
    return 200000 + int(digest[:12], 16) % 800000


@dataclass(frozen=True)
class Deployment:
    id: str
    user_id: str
    name: str
    strategy_id: str
    strategy_version_id: str
    template_key: str | None
    symbol: str
    timeframe: str
    account_ref: str
    mode: DeploymentMode
    status: DeploymentStatus
    min_paper_trades: int
    paper_trades_count: int
    daily_realized_loss_usd: Decimal
    daily_loss_date: str
    strategy_kind: str = "template"
    definition_sha256: str | None = None
    canonical_symbol: str = ""
    broker_symbol: str = ""
    magic_number: int = 3001
    baseline_backtest_run_id: str | None = None
    risk_config: RiskConfig | None = None
    execution_guards: ExecutionGuards | None = None
    required_warmup_bars: int = 25
    required_htf_timeframes: tuple[str, ...] = ()
    allow_min_lot_floor_override: bool = False
    demo_mandate: DemoMandate | None = None
    position_states: tuple[PositionManagementState, ...] = ()
    consecutive_losses: int = 0
    sim_paper_trades_count: int = 0
    last_evaluated_bar_time: datetime | None = None
    last_managed_at: datetime | None = None
    runner_error: str | None = None
    open_positions: tuple[ExpectedPositionView, ...] = ()
    pending_commands: tuple[PendingCommandRef, ...] = ()
    active_mandate_id: str | None = None
    has_unresolved_mismatch: bool = False
    last_bar_time: datetime | None = None
    last_error: str | None = None
    circuit_breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    source_demo_account_ref: str | None = None
    requires_manual_resume: bool = False
    live_disclaimer_version: str | None = None
    live_disclaimer_accepted_at: datetime | None = None
    live_max_consecutive_losses: int | None = None
    pending_settlements: tuple[PendingSettlement, ...] = ()
    settled_position_tickets: tuple[str, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def effective_canonical_symbol(self) -> str:
        return self.canonical_symbol or self.symbol

    @property
    def effective_broker_symbol(self) -> str:
        return self.broker_symbol or self.symbol

    @classmethod
    def create(
        cls,
        *,
        id: str,
        user_id: str,
        name: str,
        strategy_id: str,
        strategy_version_id: str,
        template_key: str | None,
        symbol: str,
        timeframe: str,
        account_ref: str,
        now: datetime,
        min_paper_trades: int | None = None,
        strategy_kind: str = "template",
        definition_sha256: str | None = None,
        mode_target: DeploymentMode | str | None = None,
        broker_symbol: str | None = None,
        baseline_backtest_run_id: str | None = None,
        risk_config: RiskConfig | None = None,
        execution_guards: ExecutionGuards | None = None,
        required_warmup_bars: int = 25,
        required_htf_timeframes: tuple[str, ...] = (),
        allow_min_lot_floor_override: bool = False,
    ) -> Deployment:
        clean_name = name.strip()
        if not clean_name:
            raise InvalidExecutionRequest("Deployment name is required")

        if mode_target == DeploymentMode.BROKER_DEMO or mode_target == "broker_demo":
            mode = DeploymentMode.BROKER_DEMO
            default_min = 20
        elif mode_target == DeploymentMode.SIM_PAPER or mode_target == "sim_paper":
            mode = DeploymentMode.SIM_PAPER
            default_min = 10
        else:
            mode = DeploymentMode.PAPER
            default_min = 10

        resolved_min = default_min if min_paper_trades is None else min_paper_trades
        if resolved_min < 0:
            raise InvalidExecutionRequest("min_paper_trades must be >= 0")

        canonical = symbol.strip().upper()
        resolved_broker_sym = (broker_symbol or canonical).strip().upper()
        return cls(
            id=id,
            user_id=user_id,
            name=clean_name,
            strategy_id=strategy_id,
            strategy_version_id=strategy_version_id,
            template_key=template_key,
            symbol=canonical,
            canonical_symbol=canonical,
            broker_symbol=resolved_broker_sym,
            magic_number=compute_magic_number(id),
            timeframe=timeframe.strip().upper(),
            account_ref=account_ref.strip(),
            mode=mode,
            status=DeploymentStatus.DRAFT,
            min_paper_trades=resolved_min,
            paper_trades_count=0,
            sim_paper_trades_count=0,
            daily_realized_loss_usd=Decimal("0.00"),
            daily_loss_date=now.astimezone(UTC).date().isoformat(),
            strategy_kind=strategy_kind,
            definition_sha256=definition_sha256,
            baseline_backtest_run_id=baseline_backtest_run_id,
            risk_config=risk_config,
            execution_guards=execution_guards,
            required_warmup_bars=max(1, required_warmup_bars),
            required_htf_timeframes=tuple(tf.strip().upper() for tf in required_htf_timeframes),
            allow_min_lot_floor_override=allow_min_lot_floor_override,
            created_at=now,
            updated_at=now,
        )

    def start_paper(self, now: datetime) -> Deployment:
        if self.status == DeploymentStatus.LIVE_RUNNING:
            raise DeploymentConflict(
                "Cannot switch live running deployment back to paper while active"
            )
        target_mode = (
            DeploymentMode.SIM_PAPER
            if self.mode == DeploymentMode.SIM_PAPER
            else DeploymentMode.PAPER
        )
        return replace(
            self,
            mode=target_mode,
            status=DeploymentStatus.PAPER_RUNNING,
            last_error=None,
            runner_error=None,
            updated_at=now,
        )

    def start_broker_demo(self, demo_mandate: DemoMandate, now: datetime) -> Deployment:
        if self.status == DeploymentStatus.LIVE_RUNNING:
            raise DeploymentConflict(
                "Cannot switch live running deployment to broker_demo while active"
            )
        return replace(
            self,
            mode=DeploymentMode.BROKER_DEMO,
            status=DeploymentStatus.DEMO_RUNNING,
            demo_mandate=demo_mandate,
            allow_min_lot_floor_override=demo_mandate.allow_min_lot_floor_override,
            last_error=None,
            runner_error=None,
            updated_at=now,
        )

    def pause(self, now: datetime) -> Deployment:
        return replace(self, status=DeploymentStatus.PAUSED, updated_at=now)

    def promote_live(
        self,
        mandate_id: str,
        now: datetime,
        *,
        target_account_ref: str | None = None,
        target_broker_symbol: str | None = None,
        live_disclaimer_version: str | None = None,
        live_disclaimer_accepted_at: datetime | None = None,
        live_max_consecutive_losses: int | None = None,
        is_real_target: bool = False,
    ) -> Deployment:
        if self.has_unresolved_mismatch:
            raise PromotionGateRejected("Resolve open BookMismatch before live promotion")
        if self.paper_trades_count < self.min_paper_trades:
            raise PromotionGateRejected(
                f"Promotion requires {self.min_paper_trades} broker_demo closed trades; have {self.paper_trades_count}"
            )
        new_account = (target_account_ref or self.account_ref).strip()
        new_broker_symbol = (target_broker_symbol or self.effective_broker_symbol).strip().upper()
        if is_real_target:
            return replace(
                self,
                mode=DeploymentMode.LIVE,
                status=DeploymentStatus.LIVE_RUNNING,
                source_demo_account_ref=self.source_demo_account_ref or self.account_ref,
                account_ref=new_account,
                broker_symbol=new_broker_symbol,
                active_mandate_id=mandate_id,
                allow_min_lot_floor_override=False,
                open_positions=(),
                position_states=(),
                pending_commands=(),
                pending_settlements=(),
                daily_realized_loss_usd=Decimal("0.00"),
                daily_loss_date=now.astimezone(UTC).date().isoformat(),
                consecutive_losses=0,
                circuit_breaker=CircuitBreaker(),
                requires_manual_resume=False,
                live_disclaimer_version=live_disclaimer_version,
                live_disclaimer_accepted_at=live_disclaimer_accepted_at,
                live_max_consecutive_losses=live_max_consecutive_losses,
                last_evaluated_bar_time=None,
                last_bar_time=None,
                last_error=None,
                runner_error=None,
                updated_at=now,
            )
        return replace(
            self,
            mode=DeploymentMode.LIVE,
            status=DeploymentStatus.LIVE_RUNNING,
            account_ref=new_account,
            broker_symbol=new_broker_symbol,
            active_mandate_id=mandate_id,
            last_error=None,
            runner_error=None,
            updated_at=now,
        )

    def mark_reconciling(self, reason: str, now: datetime, mismatch: bool = False) -> Deployment:
        return replace(
            self,
            status=DeploymentStatus.RECONCILING,
            has_unresolved_mismatch=self.has_unresolved_mismatch or mismatch,
            last_error=reason,
            updated_at=now,
        )

    def halt(self, reason: str, now: datetime) -> Deployment:
        return replace(
            self,
            status=DeploymentStatus.HALTED,
            last_error=reason,
            updated_at=now,
        )
