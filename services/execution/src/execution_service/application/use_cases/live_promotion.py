"""Spec 018 real-money promotion use cases: live disclaimer, 8-check preflight, manual resume."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC
from decimal import Decimal

from execution_service.application.ports.execution_ports import (
    BacktesterGateway,
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.application.use_cases.demo_pipeline import GetDeploymentParity
from execution_service.domain.circuit_breaker import CircuitBreaker
from execution_service.domain.deployment import Deployment, DeploymentMode, DeploymentStatus
from execution_service.domain.disclaimer import (
    LiveRiskDisclaimer,
    get_canonical_live_disclaimer,
)
from execution_service.domain.errors import (
    AccountModeMismatch,
    DailyLossLimitBreached,
    DeploymentConflict,
    DeploymentNotFound,
    KillSwitchActive,
    MandateExpired,
)
from execution_service.domain.models import QuoteData
from execution_service.domain.preflight import (
    LivePreflightReport,
    evaluate_live_preflight,
)
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class GetLiveDisclaimer:
    """Return the canonical immutable bilingual legal risk disclaimer for real-money LIVE."""

    def execute(self) -> LiveRiskDisclaimer:
        return get_canonical_live_disclaimer()


class GetLivePreflight:
    """Evaluate all 8 fail-closed live preflight checks against a target real MT5 account."""

    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        feed: MarketDataFeed,
        strategies: StrategyGateway,
        backtester: BacktesterGateway | None,
        clock: Clock,
        *,
        max_heartbeat_age_seconds: int = 120,
    ) -> None:
        self._store = store
        self._broker = broker
        self._feed = feed
        self._strategies = strategies
        self._backtester = backtester
        self._clock = clock
        self._max_hb_age = max_heartbeat_age_seconds

    async def execute(
        self,
        user_id: str,
        deployment_id: str,
        *,
        target_account_ref: str | None = None,
        target_broker_symbol: str | None = None,
        allow_min_lot_floor_override: bool = False,
    ) -> LivePreflightReport:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        resolved_account = (target_account_ref or dep.account_ref).strip()
        resolved_sym = (target_broker_symbol or dep.effective_broker_symbol).strip().upper()

        now = self._clock.now()
        ks = await self._store.get_kill_switch(user_id)
        kill_switch_active = ks is not None and ks.active

        account = await self._broker.get_account(user_id, resolved_account)
        hb_age: int | None = None
        if account is not None and account.last_heartbeat_at is not None:
            hb_age = int(max(0.0, (now - account.last_heartbeat_at).total_seconds()))

        list_syms = getattr(self._broker, "list_symbols", None)
        broker_sym_ok = False
        if list_syms is not None:
            quotes: list[QuoteData] = await list_syms(user_id, resolved_account)
            broker_sym_ok = any(q.symbol.upper() == resolved_sym for q in quotes)

        feed_ctx = await self._feed.load_context(
            user_id, resolved_account, resolved_sym, dep.timeframe
        )
        available_bars = len(feed_ctx.bars)
        if not broker_sym_ok and feed_ctx.quote is not None:
            broker_sym_ok = feed_ctx.quote.symbol.upper() == resolved_sym

        htf_ready = True
        htf_missing: list[str] = []
        for htf in dep.required_htf_timeframes:
            htf_ctx = await self._feed.load_context(user_id, resolved_account, resolved_sym, htf)
            if len(htf_ctx.bars) < 20:
                htf_ready = False
                htf_missing.append(f"{htf} ({len(htf_ctx.bars)}/20 bars)")

        readiness = await self._strategies.check_promotion_readiness(
            user_id, dep.strategy_id, dep.strategy_version_id
        )
        readiness_passed = bool(readiness.get("paper_ready", False))
        readiness_reasons = tuple(str(r) for r in (readiness.get("blocking_reasons") or ()))

        parity_report = None
        if self._backtester is not None:
            parity_report = await GetDeploymentParity(self._store, self._backtester).execute(
                user_id, dep.id
            )

        events = await self._store.list_events(user_id, dep.id)
        demo_orders_queued = 0
        for ev in events:
            if ev.event_type == "ORDER_QUEUED":
                demo_orders_queued += 1
            elif ev.event_type == "ORDER_FILLED" and ev.payload.get("direct_fill"):
                demo_orders_queued += 1

        return evaluate_live_preflight(
            deployment_id=dep.id,
            target_account_ref=resolved_account,
            target_broker_symbol=resolved_sym,
            account_connected=account is not None,
            heartbeat_age_seconds=hb_age,
            account_trade_mode=None if account is None else account.trade_mode,
            order_execution_enabled=False if account is None else account.order_execution_enabled,
            allow_real_execution=False if account is None else account.allow_real_execution,
            broker_symbol_available=broker_sym_ok,
            required_warmup_bars=dep.required_warmup_bars,
            available_bars=available_bars,
            htf_warmup_ready=htf_ready,
            htf_missing_details=(
                None if htf_ready else f"Missing HTF bars for {', '.join(htf_missing)}"
            ),
            promotion_readiness_passed=readiness_passed,
            promotion_readiness_reasons=readiness_reasons,
            demo_trades_count=dep.paper_trades_count,
            min_paper_trades=dep.min_paper_trades,
            has_unresolved_mismatch=dep.has_unresolved_mismatch,
            parity_report=parity_report,
            demo_orders_queued=demo_orders_queued,
            allow_min_lot_floor_override=allow_min_lot_floor_override,
            kill_switch_active=kill_switch_active,
            max_heartbeat_age_seconds=self._max_hb_age,
        )


class ResumeLiveDeployment:
    """Explicit manual resume for a paused/halted LIVE deployment after safety verification."""

    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._store = store
        self._broker = broker
        self._clock = clock
        self._ids = ids
        self._audit = audit or NoOpAuditRecorder()

    async def execute(self, user_id: str, deployment_id: str) -> Deployment:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        if dep.mode != DeploymentMode.LIVE:
            raise DeploymentConflict("Only LIVE deployments can be resumed via /resume-live")
        if dep.status not in (DeploymentStatus.PAUSED, DeploymentStatus.HALTED):
            raise DeploymentConflict(
                f"Deployment is in status {dep.status.value}; expected paused or halted"
            )
        if dep.has_unresolved_mismatch:
            raise DeploymentConflict(
                "Resolve open BookMismatch via reconcile before resuming LIVE deployment"
            )

        now = self._clock.now()
        ks = await self._store.get_kill_switch(user_id)
        if ks is not None and ks.active:
            raise KillSwitchActive()

        mandate = (
            await self._store.get_mandate(user_id, dep.active_mandate_id)
            if dep.active_mandate_id
            else None
        )
        if mandate is None or not mandate.is_active(now):
            raise MandateExpired("Active un-expired Mandate is required to resume LIVE deployment")

        account = await self._broker.get_account(user_id, dep.account_ref)
        if account is None or account.trade_mode != mandate.expected_trade_mode:
            actual = None if account is None else account.trade_mode
            raise AccountModeMismatch(
                f"Account {dep.account_ref} is trade_mode={actual!r}; expected {mandate.expected_trade_mode!r}"
            )
        if mandate.expected_trade_mode == "real" and (
            not account.order_execution_enabled or not account.allow_real_execution
        ):
            raise AccountModeMismatch(
                f"Account {dep.account_ref} has real execution locked or orders disabled"
            )

        today_utc = now.astimezone(UTC).date().isoformat()
        daily_loss = (
            dep.daily_realized_loss_usd if dep.daily_loss_date == today_utc else Decimal("0.00")
        )
        if daily_loss >= mandate.max_daily_loss_usd:
            raise DailyLossLimitBreached(
                f"Daily realized loss {daily_loss} reached limit {mandate.max_daily_loss_usd}"
            )
        if (
            dep.live_max_consecutive_losses is not None
            and dep.consecutive_losses >= dep.live_max_consecutive_losses
        ):
            raise DailyLossLimitBreached(
                f"Consecutive losses {dep.consecutive_losses} reached limit "
                f"{dep.live_max_consecutive_losses}"
            )

        resumed = replace(
            dep,
            status=DeploymentStatus.LIVE_RUNNING,
            requires_manual_resume=False,
            daily_realized_loss_usd=daily_loss,
            daily_loss_date=today_utc,
            circuit_breaker=CircuitBreaker(),
            last_error=None,
            runner_error=None,
            updated_at=now,
        )
        await self._store.save_deployment(resumed)
        await self._broker.arm_account(user_id, dep.account_ref, True)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="LIVE_RESUMED",
            payload={
                "account_ref": dep.account_ref,
                "mandate_id": mandate.id,
            },
            created_at=now,
        )
        await self._audit.record(
            AuditEventDraft(
                action="execution.live_resumed",
                service="execution",
                resource_type="deployment",
                resource_id=dep.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "deployment_id": dep.id,
                    "account_ref": dep.account_ref,
                    "mandate_id": mandate.id,
                },
            )
        )
        return resumed
