"""Execution coordinator use cases: create, paper step, promote live, reconcile, HALT."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from execution_service.application.ports.execution_ports import (
    BacktesterGateway,
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    JournalGateway,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.application.use_cases.demo_pipeline import (
    CreateDeploymentFromBacktest,
    FlattenDeployment,
    GetDeploymentParity,
    GetDeploymentPreflight,
    StartBrokerDemo,
    SyncPreflightWarmupCandles,
    parse_execution_guards,
    parse_risk_config,
)
from execution_service.application.use_cases.demo_step import (
    pause_live_siblings_and_disarm,
    step_managed_broker,
)
from execution_service.application.use_cases.live_promotion import (
    GetLiveDisclaimer,
    GetLivePreflight,
    ResumeLiveDeployment,
)
from execution_service.domain.circuit_breaker import (
    assess_data_quality,
)
from execution_service.domain.deployment import (
    Deployment,
    DeploymentMode,
    DeploymentStatus,
    PendingSettlement,
)
from execution_service.domain.disclaimer import (
    DisclaimerAcceptanceInput,
    validate_disclaimer_acceptance,
)
from execution_service.domain.errors import (
    AccountModeMismatch,
    BrokerAmbiguousTimeout,
    BrokerUnavailable,
    DeploymentConflict,
    DeploymentNotFound,
    DomainError,
    KillSwitchActive,
    LivePreflightFailed,
    ManualResumeRequired,
    PromotionGateBlocked,
    StaleMarketData,
)
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import SessionRecord, verify_ledger_chain
from execution_service.domain.mandate import Mandate, build_consent_token_sha256
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.position_manager import PositionManagementState
from execution_service.domain.preflight import (
    compute_required_warmup_bars,
    extract_required_htf_timeframes,
)
from execution_service.domain.reconcile import (
    BookMismatch,
    ExpectedPositionView,
    reconcile_positions,
)
from execution_service.domain.risk_guard import (
    ClampEvent,
    MarketConstraint,
    OrderRequest,
    evaluate_order_guard,
)
from execution_service.domain.sizing import ExecutionGuards, RiskConfig
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder

__all__ = [
    "CreateDeployment",
    "CreateDeploymentFromBacktest",
    "FlattenDeployment",
    "GetDeployment",
    "GetDeploymentParity",
    "GetDeploymentPreflight",
    "GetLiveDisclaimer",
    "GetLivePreflight",
    "ListDeploymentEvents",
    "ListDeployments",
    "PauseDeployment",
    "PromoteToLive",
    "ReconcileDeployment",
    "ResumeLiveDeployment",
    "StartBrokerDemo",
    "StartPaper",
    "StepDeployment",
    "StepResult",
    "SyncPreflightWarmupCandles",
    "TriggerKillSwitch",
    "parse_execution_guards",
    "parse_risk_config",
]


@dataclass(frozen=True)
class StepResult:
    deployment: Deployment
    executed_orders: int
    clamps: list[ClampEvent]
    mismatches: list[BookMismatch]


class CreateDeployment:
    def __init__(
        self,
        store: ExecutionStore,
        strategies: StrategyGateway,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._store = store
        self._strategies = strategies
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        *,
        user_id: str,
        name: str,
        strategy_id: str,
        strategy_version_id: str | None,
        symbol: str,
        timeframe: str,
        account_ref: str,
        min_paper_trades: int | None = None,
        mode_target: str | None = None,
        broker_symbol: str | None = None,
        baseline_backtest_run_id: str | None = None,
        risk_config: RiskConfig | None = None,
        execution_guards: ExecutionGuards | None = None,
        allow_min_lot_floor_override: bool = False,
    ) -> Deployment:
        resolved = await self._strategies.resolve_version(user_id, strategy_id, strategy_version_id)
        strategy_kind = resolved.get("kind") or (
            "custom_dsl" if resolved.get("definition") is not None else "template"
        )
        definition_sha256 = resolved.get("definition_sha256")
        warmup_bars = compute_required_warmup_bars(
            int(resolved.get("warmup_bars") or 0), resolved.get("params") or {}
        )
        htf_tfs = extract_required_htf_timeframes(resolved.get("definition"))
        now = self._clock.now()
        dep = Deployment.create(
            id=self._ids.new_id(),
            user_id=user_id,
            name=name,
            strategy_id=resolved.get("strategy_id", strategy_id),
            strategy_version_id=resolved["id"],
            template_key=resolved.get("template_key"),
            symbol=symbol,
            timeframe=timeframe,
            account_ref=account_ref,
            now=now,
            min_paper_trades=min_paper_trades,
            strategy_kind=strategy_kind,
            definition_sha256=definition_sha256,
            mode_target=mode_target,
            broker_symbol=broker_symbol,
            baseline_backtest_run_id=baseline_backtest_run_id,
            risk_config=risk_config,
            execution_guards=execution_guards,
            required_warmup_bars=warmup_bars,
            required_htf_timeframes=htf_tfs,
            allow_min_lot_floor_override=allow_min_lot_floor_override,
        )
        await self._store.create_deployment(dep)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEPLOYMENT_CREATED",
            payload={
                "symbol": dep.symbol,
                "canonical_symbol": dep.effective_canonical_symbol,
                "broker_symbol": dep.effective_broker_symbol,
                "magic_number": dep.magic_number,
                "mode": dep.mode.value,
                "timeframe": dep.timeframe,
                "account_ref": dep.account_ref,
                "strategy_kind": dep.strategy_kind,
                "definition_sha256": dep.definition_sha256,
            },
            created_at=now,
        )
        return dep


async def _enforce_custom_dsl_readiness(
    dep: Deployment, user_id: str, strategies: StrategyGateway | None
) -> None:
    if dep.strategy_kind != "custom_dsl":
        return
    if strategies is None:
        raise PromotionGateBlocked("Strategies gateway required to verify promotion readiness")
    readiness = await strategies.check_promotion_readiness(
        user_id, dep.strategy_id, dep.strategy_version_id
    )
    if not readiness.get("paper_ready", False):
        reasons = readiness.get("blocking_reasons") or ["Backtest rigor gate not satisfied"]
        raise PromotionGateBlocked("; ".join(str(r) for r in reasons))


class StartPaper:
    def __init__(
        self,
        store: ExecutionStore,
        clock: Clock,
        ids: IdGenerator,
        *,
        strategies: StrategyGateway | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._ids = ids
        self._strategies = strategies

    async def execute(self, user_id: str, deployment_id: str) -> Deployment:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        await _enforce_custom_dsl_readiness(dep, user_id, self._strategies)
        now = self._clock.now()
        updated = dep.start_paper(now)
        await self._store.save_deployment(updated)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="PAPER_STARTED",
            payload={"symbol": dep.symbol},
            created_at=now,
        )
        return updated


class PauseDeployment:
    def __init__(
        self,
        store: ExecutionStore,
        live_broker: BrokerGateway | None,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._store = store
        self._live_broker = live_broker
        self._clock = clock
        self._ids = ids

    async def execute(self, user_id: str, deployment_id: str) -> Deployment:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        now = self._clock.now()
        updated = replace(
            dep.pause(now),
            requires_manual_resume=(
                True if dep.mode == DeploymentMode.LIVE else dep.requires_manual_resume
            ),
        )
        await self._store.save_deployment(updated)
        if dep.mode == DeploymentMode.LIVE and self._live_broker is not None:
            await self._live_broker.arm_account(user_id, dep.account_ref, False)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEPLOYMENT_PAUSED",
            payload={"mode": dep.mode.value},
            created_at=now,
        )
        return updated


class PromoteToLive:
    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
        *,
        audit: AuditRecorder | None = None,
        strategies: StrategyGateway | None = None,
        backtester: BacktesterGateway | None = None,
        feed: MarketDataFeed | None = None,
    ) -> None:
        self._store = store
        self._broker = broker
        self._clock = clock
        self._ids = ids
        self._audit = audit or NoOpAuditRecorder()
        self._strategies = strategies
        self._backtester = backtester
        self._feed = feed

    async def execute(
        self,
        *,
        user_id: str,
        deployment_id: str,
        expected_trade_mode: str,
        max_daily_loss_usd: Decimal,
        max_position_lots: Decimal,
        max_open_positions: int,
        allowed_symbols: list[str],
        expires_at: datetime,
        consent_phrase: str,
        target_account_ref: str | None = None,
        target_broker_symbol: str | None = None,
        max_consecutive_losses: int = 5,
        allow_min_lot_floor_override: bool = False,
        disclaimer_input: DisclaimerAcceptanceInput | None = None,
    ) -> Deployment:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        now = self._clock.now()
        is_real = expected_trade_mode == "real"
        resolved_account = (target_account_ref or dep.account_ref).strip()
        resolved_broker_symbol = (
            (target_broker_symbol or dep.effective_broker_symbol).strip().upper()
        )
        acceptance = None

        try:
            ks = await self._store.get_kill_switch(user_id)
            if ks is not None and ks.active:
                raise KillSwitchActive()

            if is_real:
                # 1. Validate immutable legal risk disclaimer & LIVE {target_account_ref} phrase first.
                acceptance = validate_disclaimer_acceptance(
                    acceptance_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    target_account_ref=resolved_account,
                    consent_phrase=consent_phrase,
                    disclaimer_input=disclaimer_input,
                    now=now,
                )

                # 2. Enforce distinct source demo vs target real account.
                source_demo = dep.source_demo_account_ref or dep.account_ref
                if source_demo == resolved_account:
                    raise LivePreflightFailed(
                        "Real-money target_account_ref must differ from source_demo_account_ref"
                    )

                # 3. Verify magic_number uniqueness across LIVE deployments on target account.
                user_deps = await self._store.list_deployments(user_id)
                for other in user_deps:
                    if (
                        other.id != dep.id
                        and other.mode == DeploymentMode.LIVE
                        and other.account_ref == resolved_account
                        and other.magic_number == dep.magic_number
                    ):
                        raise DeploymentConflict(
                            f"Magic number {dep.magic_number} is already in use on {resolved_account}"
                        )

                # 4. Run full 8-check live preflight gate server-side.
                if self._strategies is None or self._feed is None:
                    raise LivePreflightFailed(
                        "Strategies and market data gateways are required for live preflight"
                    )
                pf = await GetLivePreflight(
                    self._store,
                    self._broker,
                    self._feed,
                    self._strategies,
                    self._backtester,
                    self._clock,
                ).execute(
                    user_id,
                    dep.id,
                    target_account_ref=resolved_account,
                    target_broker_symbol=resolved_broker_symbol,
                    allow_min_lot_floor_override=allow_min_lot_floor_override,
                )
                if not pf.ready:
                    raise LivePreflightFailed("; ".join(pf.blocking_reasons))
            else:
                await _enforce_custom_dsl_readiness(dep, user_id, self._strategies)
                # Check promotion gate first so paper shortfall fails before creating mandate.
                dep.promote_live("probe", now)

                account = await self._broker.get_account(user_id, resolved_account)
                if account is None:
                    raise AccountModeMismatch(
                        f"MT5 account {resolved_account} has no active heartbeat in mt5-bridge"
                    )
                if account.trade_mode != expected_trade_mode:
                    raise AccountModeMismatch(
                        f"Account {resolved_account} is trade_mode={account.trade_mode!r}, expected {expected_trade_mode!r}"
                    )
        except DomainError as exc:
            await self._audit.record(
                AuditEventDraft(
                    action="execution.promote_live",
                    service="execution",
                    resource_type="deployment",
                    resource_id=dep.id,
                    outcome="denied",
                    actor_role="trader",
                    user_id=user_id,
                    metadata={
                        "strategy_id": dep.strategy_id,
                        "deployment_id": dep.id,
                        "paper_trades_count": dep.paper_trades_count,
                        "target_account_ref": resolved_account,
                        "reason_code": exc.code,
                    },
                )
            )
            raise

        mandate = Mandate(
            id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            account_ref=resolved_account,
            expected_trade_mode=expected_trade_mode,
            max_daily_loss_usd=max_daily_loss_usd,
            max_position_lots=max_position_lots,
            max_open_positions=max_open_positions,
            allowed_symbols=tuple(s.strip().upper() for s in allowed_symbols if s.strip()),
            expires_at=expires_at,
            consent_token_sha256=build_consent_token_sha256(consent_phrase),
            issued_at=now,
        )
        if is_real and acceptance is not None:
            promoted = dep.promote_live(
                mandate.id,
                now,
                target_account_ref=resolved_account,
                target_broker_symbol=resolved_broker_symbol,
                live_disclaimer_version=acceptance.disclaimer_version,
                live_disclaimer_accepted_at=acceptance.accepted_at,
                live_max_consecutive_losses=max_consecutive_losses,
                is_real_target=True,
            )
            await self._store.save_disclaimer_acceptance(acceptance)
            await self._audit.record(
                AuditEventDraft(
                    action="execution.live_disclaimer_accepted",
                    service="execution",
                    resource_type="disclaimer_acceptance",
                    resource_id=acceptance.id,
                    outcome="success",
                    actor_role="trader",
                    user_id=user_id,
                    metadata={
                        "deployment_id": dep.id,
                        "disclaimer_version": acceptance.disclaimer_version,
                        "disclaimer_sha256": acceptance.disclaimer_sha256,
                        "acknowledged_account_ref": acceptance.acknowledged_account_ref,
                        "accepted_clauses": list(acceptance.accepted_clauses),
                    },
                )
            )
        else:
            promoted = replace(
                dep.promote_live(
                    mandate.id,
                    now,
                    target_account_ref=resolved_account,
                    target_broker_symbol=resolved_broker_symbol,
                ),
                open_positions=(),
            )
        await self._store.save_mandate(mandate)
        await self._audit.record(
            AuditEventDraft(
                action="execution.mandate_created",
                service="execution",
                resource_type="mandate",
                resource_id=mandate.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "mandate_id": mandate.id,
                    "deployment_id": dep.id,
                    "account_ref": resolved_account,
                    "max_daily_loss": str(mandate.max_daily_loss_usd),
                    "allowed_symbols": list(mandate.allowed_symbols),
                },
            )
        )
        await self._store.save_deployment(promoted)
        await self._broker.arm_account(user_id, resolved_account, True)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="LIVE_PROMOTED",
            payload={
                "mandate_id": mandate.id,
                "expected_trade_mode": expected_trade_mode,
                "source_demo_account_ref": promoted.source_demo_account_ref,
                "account_ref": resolved_account,
                "broker_symbol": resolved_broker_symbol,
                "consent_sha256": mandate.consent_token_sha256,
                "live_disclaimer_version": None
                if acceptance is None
                else acceptance.disclaimer_version,
            },
            created_at=now,
        )
        await self._audit.record(
            AuditEventDraft(
                action="execution.promote_live",
                service="execution",
                resource_type="deployment",
                resource_id=dep.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "strategy_id": dep.strategy_id,
                    "deployment_id": dep.id,
                    "paper_trades_count": dep.paper_trades_count,
                    "account_ref": resolved_account,
                    "mandate_id": mandate.id,
                },
            )
        )
        return promoted


class StepDeployment:
    def __init__(
        self,
        store: ExecutionStore,
        strategies: StrategyGateway,
        feed: MarketDataFeed,
        broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
        *,
        max_stale_seconds: int = 300,
        audit: AuditRecorder | None = None,
        journal_enabled: bool = False,
    ) -> None:
        self._store = store
        self._strategies = strategies
        self._feed = feed
        self._broker = broker
        self._clock = clock
        self._ids = ids
        self._max_stale_seconds = max_stale_seconds
        self._audit = audit or NoOpAuditRecorder()
        self._journal_enabled = journal_enabled

    async def execute(self, user_id: str, deployment_id: str) -> StepResult:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        ks = await self._store.get_kill_switch(user_id)
        if ks is not None and ks.active:
            raise KillSwitchActive()
        if dep.status not in (
            DeploymentStatus.PAPER_RUNNING,
            DeploymentStatus.DEMO_RUNNING,
            DeploymentStatus.LIVE_RUNNING,
        ):
            raise DeploymentConflict(f"Deployment is in status {dep.status.value}; cannot step")

        now = self._clock.now()
        if dep.circuit_breaker.is_open(now):
            raise BrokerUnavailable("Circuit breaker open after repeated broker errors")

        if dep.mode == DeploymentMode.LIVE and dep.requires_manual_resume:
            raise ManualResumeRequired(
                "LIVE deployment requires explicit manual resume via POST /resume-live"
            )

        if dep.mode in (DeploymentMode.BROKER_DEMO, DeploymentMode.LIVE):
            updated, executed, clamps = await step_managed_broker(
                dep=dep,
                user_id=user_id,
                now=now,
                store=self._store,
                strategies=self._strategies,
                feed=self._feed,
                broker=self._broker,
                ids=self._ids,
                audit=self._audit,
                journal_enabled=self._journal_enabled,
            )
            return StepResult(
                deployment=updated, executed_orders=executed, clamps=clamps, mismatches=[]
            )

        broker_symbol = dep.effective_broker_symbol
        context = await self._feed.load_context(
            user_id, dep.account_ref, broker_symbol, dep.timeframe
        )
        latest_ts = (
            context.quote.tick_time
            if context.quote is not None
            else (context.bars[-1].time if context.bars else None)
        )
        dq = assess_data_quality(latest_ts, now, max_stale_seconds=self._max_stale_seconds)
        if dq.is_stale or not context.bars:
            await self._store.append_event(
                record_id=self._ids.new_id(),
                user_id=user_id,
                deployment_id=dep.id,
                event_type="STALE_DATA",
                payload={"reason": dq.reason},
                created_at=now,
            )
            raise StaleMarketData(dq.reason)

        intents = await self._strategies.evaluate(
            user_id,
            dep.strategy_id,
            dep.strategy_version_id,
            dep.effective_canonical_symbol,
            context.bars,
            list(dep.open_positions),
        )

        clamps_all: list[ClampEvent] = []
        executed = 0
        positions = list(dep.open_positions)
        pending_cmds = list(dep.pending_commands)
        paper_trades_count = dep.paper_trades_count
        sim_paper_trades_count = dep.sim_paper_trades_count
        daily_date = now.date().isoformat()
        daily_loss = (
            dep.daily_realized_loss_usd if dep.daily_loss_date == daily_date else Decimal("0.00")
        )

        constraint = (
            MarketConstraint(
                volume_min=context.quote.volume_min,
                volume_step=context.quote.volume_step,
                volume_max=context.quote.volume_max,
            )
            if context.quote is not None
            else MarketConstraint(Decimal("0.01"), Decimal("0.01"), Decimal("100.00"))
        )

        if dep.mode == DeploymentMode.LIVE:
            mandate = (
                await self._store.get_mandate(user_id, dep.active_mandate_id)
                if dep.active_mandate_id
                else None
            )
            account = await self._broker.get_account(user_id, dep.account_ref)
            actual_mode = account.trade_mode if account is not None else None
        else:
            mandate = None
            actual_mode = None

        for intent in intents:
            command_id = f"{dep.id}:{now.strftime('%Y%m%dT%H%M%SZ')}:{intent.intent_id}"
            try:
                if dep.mode == DeploymentMode.LIVE:
                    qty, clamps = evaluate_order_guard(
                        order=OrderRequest(
                            symbol=intent.symbol,
                            side=intent.side,
                            volume_lots=intent.volume_lots,
                            reduce_only=intent.reduce_only,
                        ),
                        mandate=mandate,
                        constraint=constraint,
                        now=now,
                        daily_realized_loss_usd=daily_loss,
                        open_positions_count=len(positions),
                        actual_trade_mode=actual_mode,
                        market_open=True,
                        data_quality_stale=dq.is_stale,
                        kill_switch_active=False,
                    )
                    for cl in clamps:
                        clamps_all.append(cl)
                        await self._store.append_event(
                            record_id=self._ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="CLAMP_EVENT",
                            payload={
                                "field": cl.field,
                                "requested": cl.requested,
                                "clamped": cl.clamped,
                                "reason": cl.reason,
                            },
                            created_at=now,
                        )
                else:
                    qty = intent.volume_lots

                if intent.action == "CLOSE_POSITION" and intent.position_ticket is not None:
                    res = await self._broker.close_position(
                        user_id=user_id,
                        account_ref=dep.account_ref,
                        command_id=command_id,
                        deployment_id=dep.id,
                        position_ticket=intent.position_ticket,
                        symbol=broker_symbol,
                        volume_lots=qty,
                        magic=dep.magic_number,
                    )
                    positions = [
                        p for p in positions if p.position_ticket != intent.position_ticket
                    ]
                    if dep.mode.is_sim_paper:
                        sim_paper_trades_count += 1
                    elif dep.mode == DeploymentMode.BROKER_DEMO:
                        paper_trades_count += 1
                    executed += 1
                    await self._store.append_event(
                        record_id=self._ids.new_id(),
                        user_id=user_id,
                        deployment_id=dep.id,
                        event_type="POSITION_CLOSED",
                        payload={
                            "mode": dep.mode.value,
                            "command_id": command_id,
                            "position_ticket": intent.position_ticket,
                            "fill_price": str(res.fill_price) if res.fill_price else None,
                        },
                        created_at=now,
                    )
                elif intent.action == "OPEN_MARKET":
                    res = await self._broker.place_market_order(
                        user_id=user_id,
                        account_ref=dep.account_ref,
                        command_id=command_id,
                        deployment_id=dep.id,
                        symbol=broker_symbol,
                        side=intent.side,
                        volume_lots=qty,
                        sl=intent.sl,
                        tp=intent.tp,
                        magic=dep.magic_number,
                    )
                    if res.position_ticket is not None:
                        positions.append(
                            ExpectedPositionView(
                                position_ticket=res.position_ticket,
                                symbol=broker_symbol,
                                side=intent.side,
                                volume_lots=qty,
                                entry_price=res.fill_price or context.bars[-1].close,
                                sl=intent.sl,
                                tp=intent.tp,
                            )
                        )
                        if dep.mode.is_sim_paper:
                            sim_paper_trades_count += 1
                        executed += 1
                        await self._store.append_event(
                            record_id=self._ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="ORDER_FILLED",
                            payload={
                                "mode": dep.mode.value,
                                "command_id": command_id,
                                "position_ticket": res.position_ticket,
                                "side": intent.side,
                                "volume_lots": str(qty),
                                "direct_fill": True,
                            },
                            created_at=now,
                        )
                    else:
                        pending_cmds.append(
                            PendingCommandRef(
                                command_id=command_id,
                                broker_command_id=res.broker_command_id,
                                symbol=broker_symbol,
                                side=intent.side,
                                volume_lots=qty,
                                sl=intent.sl,
                                tp=intent.tp,
                                action="OPEN_MARKET",
                            )
                        )
                        executed += 1
                        await self._store.append_event(
                            record_id=self._ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="ORDER_QUEUED",
                            payload={
                                "mode": dep.mode.value,
                                "command_id": command_id,
                                "broker_command_id": res.broker_command_id,
                                "side": intent.side,
                                "volume_lots": str(qty),
                            },
                            created_at=now,
                        )
            except BrokerAmbiguousTimeout as exc:
                reconciling = replace(
                    dep.mark_reconciling(str(exc), now, mismatch=False),
                    circuit_breaker=dep.circuit_breaker.record_failure(now),
                    open_positions=tuple(positions),
                )
                await self._store.save_deployment(reconciling)
                await self._store.append_event(
                    record_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="AMBIGUOUS_TIMEOUT",
                    payload={"command_id": command_id, "error": str(exc)},
                    created_at=now,
                )
                return StepResult(
                    deployment=reconciling,
                    executed_orders=executed,
                    clamps=clamps_all,
                    mismatches=[],
                )
            except DomainError as exc:
                await self._store.append_event(
                    record_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="ORDER_GUARD_REJECTED",
                    payload={"command_id": command_id, "code": exc.code, "reason": str(exc)},
                    created_at=now,
                )
                raise

        updated = replace(
            dep,
            open_positions=tuple(positions),
            pending_commands=tuple(pending_cmds),
            paper_trades_count=paper_trades_count,
            sim_paper_trades_count=sim_paper_trades_count,
            daily_realized_loss_usd=daily_loss,
            daily_loss_date=daily_date,
            last_bar_time=context.bars[-1].time,
            circuit_breaker=dep.circuit_breaker.record_success(),
            updated_at=now,
        )
        await self._store.save_deployment(updated)
        return StepResult(
            deployment=updated, executed_orders=executed, clamps=clamps_all, mismatches=[]
        )


class ReconcileDeployment:
    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
        *,
        journal: JournalGateway | None = None,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._store = store
        self._broker = broker
        self._clock = clock
        self._ids = ids
        self._journal = journal
        self._audit = audit or NoOpAuditRecorder()

    @staticmethod
    def _compute_r_multiple(snapshot: PendingSettlement, net_pnl_usd: Decimal) -> Decimal | None:
        if snapshot.initial_sl is None:
            return None
        risk_dist = snapshot.initial_risk_dist
        if (risk_dist is None or risk_dist <= 0) and snapshot.entry_price > 0:
            risk_dist = abs(snapshot.entry_price - snapshot.initial_sl)
        if (
            risk_dist is None
            or risk_dist <= 0
            or snapshot.tick_size is None
            or snapshot.tick_size <= 0
            or snapshot.tick_value is None
            or snapshot.tick_value <= 0
            or snapshot.volume_lots <= 0
        ):
            return None
        initial_risk_usd = (
            (risk_dist / snapshot.tick_size) * snapshot.tick_value * snapshot.volume_lots
        )
        if initial_risk_usd <= 0:
            return None
        return (net_pnl_usd / initial_risk_usd).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    @staticmethod
    def _build_settlement_snapshot(
        pos: ExpectedPositionView,
        pos_state: PositionManagementState | None,
        now: datetime,
    ) -> PendingSettlement:
        initial_sl = pos_state.initial_sl if pos_state is not None else pos.sl
        initial_risk_dist = pos_state.initial_risk_dist if pos_state is not None else None
        entry_price = (
            pos_state.entry_price
            if pos_state is not None and pos_state.entry_price > 0
            else pos.entry_price
        )
        if (
            (initial_risk_dist is None or initial_risk_dist <= 0)
            and initial_sl is not None
            and entry_price > 0
        ):
            initial_risk_dist = abs(entry_price - initial_sl)
        return PendingSettlement(
            position_ticket=pos.position_ticket,
            initial_sl=initial_sl,
            initial_risk_dist=initial_risk_dist,
            entry_price=entry_price,
            volume_lots=pos.volume_lots,
            tick_value=None if pos_state is None else pos_state.tick_value,
            tick_size=None if pos_state is None else pos_state.tick_size,
            side=pos.side,
            symbol=pos.symbol,
            closed_detected_at=now,
        )

    async def execute(
        self,
        user_id: str,
        deployment_id: str,
        *,
        settle_broker_closures: bool = False,
    ) -> tuple[Deployment, list[BookMismatch]]:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        now = self._clock.now()
        today_utc = now.astimezone(UTC).date().isoformat()
        positions = list(dep.open_positions)
        pos_states = list(dep.position_states)
        pending_settlements = list(dep.pending_settlements)
        settled_tickets = set(dep.settled_position_tickets)
        settled_order = list(dep.settled_position_tickets)
        remaining_pending: list[PendingCommandRef] = []
        get_cmd = getattr(self._broker, "get_command", None)
        paper_trades_count = dep.paper_trades_count
        daily_loss_date = today_utc
        daily_loss = (
            dep.daily_realized_loss_usd if dep.daily_loss_date == today_utc else Decimal("0.00")
        )
        consecutive_losses = dep.consecutive_losses

        def _enqueue_settlement(ticket: int) -> None:
            t_str = str(ticket)
            if t_str in settled_tickets:
                return
            if any(ps.position_ticket == ticket for ps in pending_settlements):
                return
            pos_obj = next((p for p in positions if p.position_ticket == ticket), None)
            if pos_obj is None:
                return
            ps_obj = next((s for s in pos_states if s.position_ticket == ticket), None)
            pending_settlements.append(self._build_settlement_snapshot(pos_obj, ps_obj, now))

        for pc in dep.pending_commands:
            if get_cmd is None:
                remaining_pending.append(pc)
                continue
            cmd_res = await get_cmd(user_id, pc.broker_command_id)
            if cmd_res is None or cmd_res.status in ("PENDING", "LEASED"):
                remaining_pending.append(pc)
                continue
            if cmd_res.status == "ACKED_DONE" and pc.action == "FLATTEN_ALL":
                if self._journal is not None:
                    for p in positions:
                        _enqueue_settlement(p.position_ticket)
                if dep.mode == DeploymentMode.BROKER_DEMO:
                    paper_trades_count += len(positions)
                positions = []
                pos_states = []
                continue
            if cmd_res.status == "ACKED_DONE" and pc.action == "CLOSE_POSITION":
                if self._journal is not None and pc.position_ticket is not None:
                    _enqueue_settlement(pc.position_ticket)
                positions = [p for p in positions if p.position_ticket != pc.position_ticket]
                pos_states = [ps for ps in pos_states if ps.position_ticket != pc.position_ticket]
                if dep.mode == DeploymentMode.BROKER_DEMO:
                    paper_trades_count += 1
                if self._journal is None:
                    await self._store.append_event(
                        record_id=self._ids.new_id(),
                        user_id=user_id,
                        deployment_id=dep.id,
                        event_type="POSITION_CLOSED",
                        payload={
                            "mode": dep.mode.value,
                            "command_id": pc.command_id,
                            "position_ticket": pc.position_ticket,
                            "fill_price": str(cmd_res.fill_price) if cmd_res.fill_price else None,
                        },
                        created_at=now,
                    )
                continue
            if cmd_res.status == "ACKED_DONE" and pc.action == "MODIFY_SL_TP":
                positions = [
                    replace(p, sl=pc.sl, tp=pc.tp) if p.position_ticket == pc.position_ticket else p
                    for p in positions
                ]
                pos_states = [
                    replace(
                        ps,
                        current_sl=pc.sl,
                        current_tp=pc.tp,
                        be_triggered=(
                            ps.be_triggered
                            or (
                                pc.sl is not None
                                and ps.entry_price > 0
                                and (
                                    (ps.side.upper() == "BUY" and pc.sl >= ps.entry_price)
                                    or (ps.side.upper() == "SELL" and pc.sl <= ps.entry_price)
                                )
                            )
                        ),
                        be_triggered_at=(
                            ps.be_triggered_at
                            if ps.be_triggered_at is not None
                            else (
                                now
                                if (
                                    pc.sl is not None
                                    and ps.entry_price > 0
                                    and (
                                        (ps.side.upper() == "BUY" and pc.sl >= ps.entry_price)
                                        or (ps.side.upper() == "SELL" and pc.sl <= ps.entry_price)
                                    )
                                )
                                else None
                            )
                        ),
                        last_modify_command_id=None,
                        updated_at=now,
                    )
                    if ps.position_ticket == pc.position_ticket
                    else ps
                    for ps in pos_states
                ]
                continue
            if cmd_res.status == "ACKED_DONE" and cmd_res.position_ticket is not None:
                entry_px = cmd_res.fill_price or Decimal("0")
                positions.append(
                    ExpectedPositionView(
                        position_ticket=cmd_res.position_ticket,
                        symbol=pc.symbol,
                        side=pc.side,
                        volume_lots=pc.volume_lots,
                        entry_price=entry_px,
                        sl=pc.sl,
                        tp=pc.tp,
                    )
                )
                if not any(ps.position_ticket == cmd_res.position_ticket for ps in pos_states):
                    risk_dist = (
                        abs(entry_px - pc.sl) if pc.sl is not None and entry_px > 0 else None
                    )
                    pos_states.append(
                        PositionManagementState(
                            deployment_id=dep.id,
                            position_ticket=cmd_res.position_ticket,
                            symbol=pc.symbol,
                            side=pc.side,
                            entry_price=entry_px,
                            initial_sl=pc.sl,
                            initial_risk_dist=risk_dist,
                            current_sl=pc.sl,
                            current_tp=pc.tp,
                            updated_at=now,
                        )
                    )
                await self._store.append_event(
                    record_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="ORDER_FILLED",
                    payload={
                        "mode": dep.mode.value,
                        "command_id": pc.command_id,
                        "position_ticket": cmd_res.position_ticket,
                    },
                    created_at=now,
                )
            elif cmd_res.status == "AMBIGUOUS_TIMEOUT":
                reconciling = replace(
                    dep.mark_reconciling(cmd_res.message or "Ambiguous EA ack", now),
                    open_positions=tuple(positions),
                    position_states=tuple(pos_states),
                    pending_commands=tuple(remaining_pending),
                    pending_settlements=tuple(pending_settlements),
                    settled_position_tickets=tuple(settled_order),
                    daily_realized_loss_usd=daily_loss,
                    daily_loss_date=daily_loss_date,
                    consecutive_losses=consecutive_losses,
                    requires_manual_resume=(
                        True if dep.mode == DeploymentMode.LIVE else dep.requires_manual_resume
                    ),
                )
                await self._store.save_deployment(reconciling)
                await self._store.append_event(
                    record_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="AMBIGUOUS_TIMEOUT",
                    payload={"command_id": pc.command_id, "message": cmd_res.message},
                    created_at=now,
                )
                return reconciling, []
            else:
                if pc.action == "MODIFY_SL_TP" and pc.position_ticket is not None:
                    pos_states = [
                        replace(ps, last_modify_command_id=None, updated_at=now)
                        if ps.position_ticket == pc.position_ticket
                        else ps
                        for ps in pos_states
                    ]
                await self._store.append_event(
                    record_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="ORDER_REJECTED",
                    payload={"command_id": pc.command_id, "status": cmd_res.status},
                    created_at=now,
                )

        actual = await self._broker.list_open_positions(user_id, dep.account_ref)
        if settle_broker_closures and dep.mode in (DeploymentMode.BROKER_DEMO, DeploymentMode.LIVE):
            actual_tickets = {a.ticket for a in actual}
            still_open: list[ExpectedPositionView] = []
            for p in positions:
                if p.position_ticket in actual_tickets:
                    still_open.append(p)
                else:
                    if dep.mode == DeploymentMode.BROKER_DEMO:
                        paper_trades_count += 1
                    _enqueue_settlement(p.position_ticket)
                    pos_states = [
                        ps for ps in pos_states if ps.position_ticket != p.position_ticket
                    ]
                    if self._journal is None:
                        await self._store.append_event(
                            record_id=self._ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="POSITION_CLOSED",
                            payload={
                                "mode": dep.mode.value,
                                "command_id": f"broker-close:{p.position_ticket}",
                                "position_ticket": p.position_ticket,
                                "reason": "BROKER_SL_TP_OR_EXTERNAL_CLOSE",
                            },
                            created_at=now,
                        )
            positions = still_open

        remaining_settlements: list[PendingSettlement] = []
        if pending_settlements:
            for snap in pending_settlements:
                t_str = str(snap.position_ticket)
                if t_str in settled_tickets:
                    continue
                if self._journal is None:
                    remaining_settlements.append(snap)
                    continue
                trade = await self._journal.get_trade_by_position(user_id, dep.account_ref, t_str)
                if trade is None or trade.source != "mt5":
                    remaining_settlements.append(snap)
                    continue
                net_pnl = trade.net_pnl_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                r_mult = self._compute_r_multiple(snap, net_pnl)
                trade_close_date = trade.close_time.astimezone(UTC).date().isoformat()
                if net_pnl < 0 and trade_close_date == today_utc:
                    daily_loss = (daily_loss + abs(net_pnl)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                if net_pnl > 0:
                    consecutive_losses = 0
                elif net_pnl < 0:
                    consecutive_losses += 1
                settled_tickets.add(t_str)
                settled_order.append(t_str)
                await self._store.append_event(
                    record_id=self._ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="POSITION_CLOSED",
                    payload={
                        "mode": dep.mode.value,
                        "command_id": f"broker-close:{snap.position_ticket}",
                        "position_ticket": snap.position_ticket,
                        "net_pnl_usd": str(net_pnl),
                        "r_multiple": None if r_mult is None else str(r_mult),
                        "close_time": trade.close_time.astimezone(UTC)
                        .isoformat()
                        .replace("+00:00", "Z"),
                        "settled_from_journal": True,
                        "reason": "BROKER_SL_TP_OR_EXTERNAL_CLOSE",
                    },
                    created_at=now,
                )

        mismatches = reconcile_positions(
            positions,
            actual,
            tracked_magic=dep.magic_number,
            strict_magic=(dep.mode in (DeploymentMode.BROKER_DEMO, DeploymentMode.LIVE)),
        )
        if mismatches:
            halted = replace(
                dep.halt("BookMismatch detected during reconciliation", now),
                open_positions=tuple(positions),
                position_states=tuple(pos_states),
                pending_commands=tuple(remaining_pending),
                pending_settlements=tuple(remaining_settlements),
                settled_position_tickets=tuple(settled_order),
                paper_trades_count=paper_trades_count,
                daily_realized_loss_usd=daily_loss,
                daily_loss_date=daily_loss_date,
                consecutive_losses=consecutive_losses,
                has_unresolved_mismatch=True,
                requires_manual_resume=(
                    True if dep.mode == DeploymentMode.LIVE else dep.requires_manual_resume
                ),
            )
            await self._store.save_deployment(halted)
            if dep.mode == DeploymentMode.LIVE:
                await pause_live_siblings_and_disarm(
                    store=self._store,
                    broker=self._broker,
                    ids=self._ids,
                    audit=self._audit,
                    user_id=user_id,
                    account_ref=dep.account_ref,
                    trigger_deployment_id=dep.id,
                    reason="BookMismatch detected during reconciliation",
                    now=now,
                )
            else:
                await self._broker.arm_account(user_id, dep.account_ref, False)
            await self._store.append_event(
                record_id=self._ids.new_id(),
                user_id=user_id,
                deployment_id=dep.id,
                event_type="BOOK_MISMATCH",
                payload={
                    "mismatches": [
                        {
                            "symbol": m.symbol,
                            "position_ticket": m.position_ticket,
                            "reason": m.reason,
                        }
                        for m in mismatches
                    ]
                },
                created_at=now,
            )
            return halted, mismatches

        cleared = replace(
            dep,
            status=(
                DeploymentStatus.PAUSED
                if dep.status == DeploymentStatus.RECONCILING
                else dep.status
            ),
            open_positions=tuple(positions),
            position_states=tuple(pos_states),
            pending_commands=tuple(remaining_pending),
            pending_settlements=tuple(remaining_settlements),
            settled_position_tickets=tuple(settled_order),
            paper_trades_count=paper_trades_count,
            daily_realized_loss_usd=daily_loss,
            daily_loss_date=daily_loss_date,
            consecutive_losses=consecutive_losses,
            has_unresolved_mismatch=False,
            last_error=None,
            updated_at=now,
        )
        await self._store.save_deployment(cleared)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="RECONCILE_OK",
            payload={"open_positions": len(actual)},
            created_at=now,
        )
        return cleared, []


class TriggerKillSwitch:
    def __init__(
        self,
        store: ExecutionStore,
        live_broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._store = store
        self._live_broker = live_broker
        self._clock = clock
        self._ids = ids
        self._audit = audit or NoOpAuditRecorder()

    async def halt(self, user_id: str, reason: str) -> tuple[KillSwitchState, int]:
        now = self._clock.now()
        existing = await self._store.get_kill_switch(user_id) or KillSwitchState.idle(user_id, now)
        halted_ks = existing.activate(reason, now)
        await self._store.save_kill_switch(halted_ks)

        deployments = await self._store.list_deployments(user_id)
        halted_count = 0
        for dep in deployments:
            if dep.status != DeploymentStatus.HALTED:
                halted = replace(
                    dep.halt(halted_ks.reason, now),
                    requires_manual_resume=(
                        True if dep.mode == DeploymentMode.LIVE else dep.requires_manual_resume
                    ),
                )
                await self._store.save_deployment(halted)
                halted_count += 1
            if dep.mode == DeploymentMode.LIVE:
                for pos in dep.open_positions:
                    try:
                        await self._live_broker.close_position(
                            user_id=user_id,
                            account_ref=dep.account_ref,
                            command_id=f"halt-{dep.id}-{pos.position_ticket}-{self._ids.new_id()[:8]}",
                            deployment_id=dep.id,
                            position_ticket=pos.position_ticket,
                            symbol=pos.symbol,
                            volume_lots=pos.volume_lots,
                            magic=dep.magic_number,
                        )
                    except DomainError:
                        pass
                await self._live_broker.arm_account(user_id, dep.account_ref, False)
            await self._store.append_event(
                record_id=self._ids.new_id(),
                user_id=user_id,
                deployment_id=dep.id,
                event_type="KILL_SWITCH_HALT",
                payload={"reason": halted_ks.reason},
                created_at=now,
            )
        try:
            await self._audit.record(
                AuditEventDraft(
                    action="execution.halt",
                    service="execution",
                    resource_type="kill_switch",
                    resource_id=user_id,
                    outcome="success",
                    actor_role="trader",
                    user_id=user_id,
                    metadata={
                        "scope": "global",
                        "reason": halted_ks.reason,
                        "halted_count": halted_count,
                    },
                )
            )
        except Exception:
            pass
        return halted_ks, halted_count

    async def resume(self, user_id: str) -> KillSwitchState:
        now = self._clock.now()
        existing = await self._store.get_kill_switch(user_id) or KillSwitchState.idle(user_id, now)
        resumed = existing.resume(now)
        await self._store.save_kill_switch(resumed)
        await self._audit.record(
            AuditEventDraft(
                action="execution.resume",
                service="execution",
                resource_type="kill_switch",
                resource_id=user_id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={"deployment_id": None, "reconciled": True},
            )
        )
        return resumed

    async def get(self, user_id: str) -> KillSwitchState:
        existing = await self._store.get_kill_switch(user_id)
        return (
            existing if existing is not None else KillSwitchState.idle(user_id, self._clock.now())
        )


class ListDeployments:
    def __init__(self, store: ExecutionStore) -> None:
        self._store = store

    async def execute(self, user_id: str) -> list[Deployment]:
        return await self._store.list_deployments(user_id)


class GetDeployment:
    def __init__(self, store: ExecutionStore) -> None:
        self._store = store

    async def execute(self, user_id: str, deployment_id: str) -> Deployment:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        return dep


class ListDeploymentEvents:
    def __init__(self, store: ExecutionStore) -> None:
        self._store = store

    async def execute(self, user_id: str, deployment_id: str) -> tuple[list[SessionRecord], bool]:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")
        records = await self._store.list_events(user_id, deployment_id)
        chain_valid = verify_ledger_chain(records) if records else True
        return records, chain_valid
