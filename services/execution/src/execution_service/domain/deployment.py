"""Bot deployment aggregate enforcing Paper -> Promotion Gate -> Live lifecycle."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from execution_service.domain.circuit_breaker import CircuitBreaker
from execution_service.domain.errors import (
    DeploymentConflict,
    InvalidExecutionRequest,
    PromotionGateRejected,
)
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.reconcile import ExpectedPositionView


class DeploymentMode(StrEnum):
    PAPER = "paper"
    LIVE = "live"


class DeploymentStatus(StrEnum):
    DRAFT = "draft"
    PAPER_RUNNING = "paper_running"
    PAUSED = "paused"
    LIVE_RUNNING = "live_running"
    RECONCILING = "reconciling"
    HALTED = "halted"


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
    open_positions: tuple[ExpectedPositionView, ...] = ()
    pending_commands: tuple[PendingCommandRef, ...] = ()
    active_mandate_id: str | None = None
    has_unresolved_mismatch: bool = False
    last_bar_time: datetime | None = None
    last_error: str | None = None
    circuit_breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    created_at: datetime | None = None
    updated_at: datetime | None = None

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
        min_paper_trades: int = 10,
        strategy_kind: str = "template",
        definition_sha256: str | None = None,
    ) -> Deployment:
        clean_name = name.strip()
        if not clean_name:
            raise InvalidExecutionRequest("Deployment name is required")
        if min_paper_trades < 0:
            raise InvalidExecutionRequest("min_paper_trades must be >= 0")
        return cls(
            id=id,
            user_id=user_id,
            name=clean_name,
            strategy_id=strategy_id,
            strategy_version_id=strategy_version_id,
            template_key=template_key,
            symbol=symbol.strip().upper(),
            timeframe=timeframe.strip().upper(),
            account_ref=account_ref.strip(),
            mode=DeploymentMode.PAPER,
            status=DeploymentStatus.DRAFT,
            min_paper_trades=min_paper_trades,
            paper_trades_count=0,
            daily_realized_loss_usd=Decimal("0.00"),
            daily_loss_date=now.date().isoformat(),
            strategy_kind=strategy_kind,
            definition_sha256=definition_sha256,
            created_at=now,
            updated_at=now,
        )

    def start_paper(self, now: datetime) -> Deployment:
        if self.status == DeploymentStatus.LIVE_RUNNING:
            raise DeploymentConflict(
                "Cannot switch live running deployment back to paper while active"
            )
        return replace(
            self,
            mode=DeploymentMode.PAPER,
            status=DeploymentStatus.PAPER_RUNNING,
            last_error=None,
            updated_at=now,
        )

    def pause(self, now: datetime) -> Deployment:
        return replace(self, status=DeploymentStatus.PAUSED, updated_at=now)

    def promote_live(self, mandate_id: str, now: datetime) -> Deployment:
        if self.has_unresolved_mismatch:
            raise PromotionGateRejected("Resolve open BookMismatch before live promotion")
        if self.paper_trades_count < self.min_paper_trades:
            raise PromotionGateRejected(
                f"Promotion requires {self.min_paper_trades} paper trades; have {self.paper_trades_count}"
            )
        return replace(
            self,
            mode=DeploymentMode.LIVE,
            status=DeploymentStatus.LIVE_RUNNING,
            active_mandate_id=mandate_id,
            last_error=None,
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
