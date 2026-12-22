"""Spec 016 broker_demo pipeline use cases: from-backtest, preflight, sync, start, flatten, parity."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from execution_service.application.ports.execution_ports import (
    BacktesterGateway,
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.domain.circuit_breaker import TIMEFRAME_SECONDS
from execution_service.domain.deployment import DemoMandate, Deployment, DeploymentMode
from execution_service.domain.errors import (
    AccountModeMismatch,
    BacktestNotCompleted,
    BacktestRunNotFound,
    DeploymentConflict,
    DeploymentNotFound,
    KillSwitchActive,
    PreflightFailed,
    VersionSaveRequired,
)
from execution_service.domain.models import PendingCommandRef, QuoteData
from execution_service.domain.parity import (
    BaselineMetrics,
    DemoTradeSample,
    ParityDriftReport,
    compute_parity_drift,
)
from execution_service.domain.preflight import (
    PreflightReport,
    compute_required_warmup_bars,
    evaluate_preflight,
    extract_required_htf_timeframes,
)
from execution_service.domain.sizing import ExecutionGuards, RiskConfig
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


def _opt_dec(val: Any) -> Decimal | None:
    if val is None:
        return None
    return Decimal(str(val))


def parse_risk_config(raw: dict[str, Any] | None) -> RiskConfig | None:
    if raw is None:
        return None
    return RiskConfig(
        sl_mode=raw.get("sl_mode", "atr_multiple"),
        sl_atr_mult=_opt_dec(raw.get("sl_atr_mult")),
        sl_pips=_opt_dec(raw.get("sl_pips")),
        tp_mode=raw.get("tp_mode", "rr_multiple"),
        target_rr=_opt_dec(raw.get("target_rr")),
        tp_atr_mult=_opt_dec(raw.get("tp_atr_mult")),
        tp_pips=_opt_dec(raw.get("tp_pips")),
        sizing_mode=raw.get("sizing_mode", "fixed_lots"),
        fixed_lots=_opt_dec(raw.get("fixed_lots")),
        risk_pct=_opt_dec(raw.get("risk_pct")),
        risk_usd=_opt_dec(raw.get("risk_usd")),
        be_trigger_r=_opt_dec(raw.get("be_trigger_r")),
        be_offset_pips=_opt_dec(raw.get("be_offset_pips")) or Decimal("0"),
        trail_mode=raw.get("trail_mode", "none"),
        trail_atr_mult=_opt_dec(raw.get("trail_atr_mult")),
        trail_r_mult=_opt_dec(raw.get("trail_r_mult")),
    )


def parse_execution_guards(raw: dict[str, Any] | None) -> ExecutionGuards | None:
    if raw is None:
        return None
    return ExecutionGuards(
        session_start_utc=raw.get("session_start_utc"),
        session_end_utc=raw.get("session_end_utc"),
        max_spread_pips=_opt_dec(raw.get("max_spread_pips")),
        max_spread_to_sl_ratio=_opt_dec(raw.get("max_spread_to_sl_ratio")) or Decimal("0.15"),
    )


def _params_equal(run_params: dict[str, Any], version_params: dict[str, Any]) -> bool:
    if set(run_params.keys()) != set(version_params.keys()):
        return False
    for key, rv in run_params.items():
        vv = version_params[key]
        if (
            isinstance(rv, (int, float, Decimal))
            and not isinstance(rv, bool)
            and isinstance(vv, (int, float, Decimal))
            and not isinstance(vv, bool)
        ):
            if Decimal(str(rv)) != Decimal(str(vv)):
                return False
        elif rv != vv:
            return False
    return True


class CreateDeploymentFromBacktest:
    def __init__(
        self,
        store: ExecutionStore,
        backtester: BacktesterGateway,
        strategies: StrategyGateway,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._store = store
        self._backtester = backtester
        self._strategies = strategies
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        *,
        user_id: str,
        run_id: str,
        account_ref: str,
        name: str | None = None,
        broker_symbol: str | None = None,
        min_paper_trades: int = 20,
        allow_min_lot_floor_override: bool = False,
    ) -> Deployment:
        run = await self._backtester.get_run(user_id, run_id)
        if run is None:
            raise BacktestRunNotFound(f"Backtest run {run_id} not found")
        if run.get("status") != "completed":
            raise BacktestNotCompleted(
                f"Backtest run {run_id} is in status {run.get('status')!r}; must be completed"
            )

        version = await self._strategies.resolve_version(
            user_id, run["strategy_id"], run["strategy_version_id"]
        )
        run_params = dict(run.get("params") or {})
        ver_params = dict(version.get("params") or {})
        if not _params_equal(run_params, ver_params):
            raise VersionSaveRequired(
                "Backtest used unsaved params_override; save a new strategy version first"
            )
        if run.get("definition_sha256") != version.get("definition_sha256"):
            raise VersionSaveRequired(
                "Backtest definition_sha256 differs from pinned strategy version; save a new version first"
            )

        strategy_kind = (
            version.get("kind")
            or run.get("strategy_kind")
            or ("custom_dsl" if version.get("definition") is not None else "template")
        )
        warmup_bars = compute_required_warmup_bars(int(version.get("warmup_bars") or 0), ver_params)
        htf_tfs = extract_required_htf_timeframes(version.get("definition"))
        canonical_sym = str(run["symbol"]).strip().upper()
        resolved_name = (
            name.strip() if name and name.strip() else f"{canonical_sym} {run['timeframe']} Demo"
        )
        now = self._clock.now()
        dep = Deployment.create(
            id=self._ids.new_id(),
            user_id=user_id,
            name=resolved_name,
            strategy_id=version.get("strategy_id", run["strategy_id"]),
            strategy_version_id=version["id"],
            template_key=version.get("template_key") or run.get("template_key"),
            symbol=canonical_sym,
            timeframe=str(run["timeframe"]).strip().upper(),
            account_ref=account_ref,
            now=now,
            min_paper_trades=min_paper_trades,
            strategy_kind=strategy_kind,
            definition_sha256=version.get("definition_sha256"),
            mode_target=DeploymentMode.BROKER_DEMO,
            broker_symbol=broker_symbol or canonical_sym,
            baseline_backtest_run_id=run["id"],
            risk_config=parse_risk_config(run.get("risk_config")),
            execution_guards=parse_execution_guards(run.get("execution_guards")),
            required_warmup_bars=warmup_bars,
            required_htf_timeframes=htf_tfs,
            allow_min_lot_floor_override=allow_min_lot_floor_override,
        )
        await self._store.create_deployment(dep)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEPLOYMENT_CREATED_FROM_BACKTEST",
            payload={
                "baseline_backtest_run_id": dep.baseline_backtest_run_id,
                "canonical_symbol": dep.effective_canonical_symbol,
                "broker_symbol": dep.effective_broker_symbol,
                "magic_number": dep.magic_number,
                "required_warmup_bars": dep.required_warmup_bars,
                "required_htf_timeframes": list(dep.required_htf_timeframes),
            },
            created_at=now,
        )
        return dep


class GetDeploymentPreflight:
    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        feed: MarketDataFeed,
        strategies: StrategyGateway,
        clock: Clock,
        *,
        max_heartbeat_age_seconds: int = 120,
    ) -> None:
        self._store = store
        self._broker = broker
        self._feed = feed
        self._strategies = strategies
        self._clock = clock
        self._max_hb_age = max_heartbeat_age_seconds

    async def execute(self, user_id: str, deployment_id: str) -> PreflightReport:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        now = self._clock.now()
        ks = await self._store.get_kill_switch(user_id)
        kill_switch_active = ks is not None and ks.active

        account = await self._broker.get_account(user_id, dep.account_ref)
        hb_age: int | None = None
        if account is not None and account.last_heartbeat_at is not None:
            hb_age = int(max(0.0, (now - account.last_heartbeat_at).total_seconds()))

        broker_sym = dep.effective_broker_symbol
        list_syms = getattr(self._broker, "list_symbols", None)
        broker_sym_ok = False
        if list_syms is not None:
            quotes: list[QuoteData] = await list_syms(user_id, dep.account_ref)
            broker_sym_ok = any(q.symbol.upper() == broker_sym for q in quotes)

        feed_ctx = await self._feed.load_context(
            user_id, dep.account_ref, broker_sym, dep.timeframe
        )
        available_bars = len(feed_ctx.bars)
        if not broker_sym_ok and feed_ctx.quote is not None:
            broker_sym_ok = feed_ctx.quote.symbol.upper() == broker_sym

        htf_ready = True
        htf_missing: list[str] = []
        for htf in dep.required_htf_timeframes:
            htf_ctx = await self._feed.load_context(user_id, dep.account_ref, broker_sym, htf)
            if len(htf_ctx.bars) < 20:
                htf_ready = False
                htf_missing.append(f"{htf} ({len(htf_ctx.bars)}/20 bars)")

        readiness = await self._strategies.check_promotion_readiness(
            user_id, dep.strategy_id, dep.strategy_version_id
        )
        readiness_passed = bool(readiness.get("paper_ready", False))
        readiness_reasons = tuple(str(r) for r in (readiness.get("blocking_reasons") or ()))

        return evaluate_preflight(
            deployment_id=dep.id,
            account_connected=account is not None,
            heartbeat_age_seconds=hb_age,
            account_trade_mode=None if account is None else account.trade_mode,
            order_execution_enabled=False if account is None else account.order_execution_enabled,
            broker_symbol=broker_sym,
            broker_symbol_available=broker_sym_ok,
            required_warmup_bars=dep.required_warmup_bars,
            available_bars=available_bars,
            htf_warmup_ready=htf_ready,
            htf_missing_details=(
                None if htf_ready else f"Missing HTF bars for {', '.join(htf_missing)}"
            ),
            promotion_readiness_passed=readiness_passed,
            promotion_readiness_reasons=readiness_reasons,
            kill_switch_active=kill_switch_active,
            max_heartbeat_age_seconds=self._max_hb_age,
        )


class SyncPreflightWarmupCandles:
    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._store = store
        self._broker = broker
        self._clock = clock
        self._ids = ids

    async def execute(self, user_id: str, deployment_id: str) -> list[dict[str, Any]]:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        fetch_fn = getattr(self._broker, "fetch_candles", None)
        if fetch_fn is None:
            raise DeploymentConflict("Broker gateway does not support FETCH_CANDLES")

        now = self._clock.now()
        broker_sym = dep.effective_broker_symbol
        timeframes = [dep.timeframe] + [
            tf for tf in dep.required_htf_timeframes if tf != dep.timeframe
        ]
        jobs: list[dict[str, Any]] = []
        for tf in timeframes:
            tf_sec = TIMEFRAME_SECONDS.get(tf.upper(), 900)
            bars_needed = max(dep.required_warmup_bars, 50)
            # 3x buffer covers weekend gaps cleanly when fetching historical MT5 bars.
            start_time = now - timedelta(seconds=tf_sec * bars_needed * 3)
            cmd_id = f"sync:{dep.id}:{tf}:{self._ids.new_id()[:8]}"
            res = await fetch_fn(
                user_id=user_id,
                account_ref=dep.account_ref,
                command_id=cmd_id,
                deployment_id=dep.id,
                symbol=broker_sym,
                timeframe=tf,
                start_time=start_time,
                end_time=now,
            )
            jobs.append(
                {
                    "command_id": res.command_id,
                    "broker_command_id": res.broker_command_id,
                    "symbol": broker_sym,
                    "timeframe": tf,
                    "status": res.status,
                }
            )
        return jobs


class StartBrokerDemo:
    def __init__(
        self,
        store: ExecutionStore,
        broker: BrokerGateway,
        feed: MarketDataFeed,
        strategies: StrategyGateway,
        clock: Clock,
        ids: IdGenerator,
        *,
        audit: AuditRecorder | None = None,
        max_heartbeat_age_seconds: int = 120,
    ) -> None:
        self._store = store
        self._broker = broker
        self._feed = feed
        self._strategies = strategies
        self._clock = clock
        self._ids = ids
        self._audit = audit or NoOpAuditRecorder()
        self._preflight = GetDeploymentPreflight(
            store,
            broker,
            feed,
            strategies,
            clock,
            max_heartbeat_age_seconds=max_heartbeat_age_seconds,
        )

    async def execute(
        self,
        *,
        user_id: str,
        deployment_id: str,
        max_daily_loss_usd: Decimal,
        max_position_lots: Decimal,
        max_open_positions: int,
        max_consecutive_losses: int,
        auto_pause_on_breach: bool = True,
        allow_min_lot_floor_override: bool = False,
    ) -> Deployment:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        ks = await self._store.get_kill_switch(user_id)
        if ks is not None and ks.active:
            raise KillSwitchActive()

        account = await self._broker.get_account(user_id, dep.account_ref)
        actual_mode = None if account is None else account.trade_mode
        if account is None or actual_mode != "demo":
            await self._audit.record(
                AuditEventDraft(
                    action="execution.demo_mode_violation",
                    service="execution",
                    resource_type="deployment",
                    resource_id=dep.id,
                    outcome="denied",
                    actor_role="trader",
                    user_id=user_id,
                    metadata={
                        "deployment_id": dep.id,
                        "account_ref": dep.account_ref,
                        "actual_trade_mode": actual_mode,
                    },
                )
            )
            raise AccountModeMismatch(
                f"Account {dep.account_ref} has trade_mode={actual_mode!r}; broker_demo requires 'demo'"
            )

        report = await self._preflight.execute(user_id, deployment_id)
        if not report.ready:
            raise PreflightFailed("; ".join(report.blocking_reasons))

        mandate = DemoMandate(
            max_daily_loss_usd=max_daily_loss_usd,
            max_position_lots=max_position_lots,
            max_open_positions=max_open_positions,
            max_consecutive_losses=max_consecutive_losses,
            auto_pause_on_breach=auto_pause_on_breach,
            allow_min_lot_floor_override=allow_min_lot_floor_override,
        )
        now = self._clock.now()
        started = dep.start_broker_demo(mandate, now)
        await self._store.save_deployment(started)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEMO_STARTED",
            payload={
                "account_ref": dep.account_ref,
                "broker_symbol": dep.effective_broker_symbol,
                "magic_number": dep.magic_number,
                "max_daily_loss_usd": str(max_daily_loss_usd),
                "max_position_lots": str(max_position_lots),
                "max_open_positions": max_open_positions,
                "max_consecutive_losses": max_consecutive_losses,
                "allow_min_lot_floor_override": allow_min_lot_floor_override,
            },
            created_at=now,
        )
        await self._audit.record(
            AuditEventDraft(
                action="execution.demo_started",
                service="execution",
                resource_type="deployment",
                resource_id=dep.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "deployment_id": dep.id,
                    "strategy_id": dep.strategy_id,
                    "broker_symbol": dep.effective_broker_symbol,
                    "magic_number": dep.magic_number,
                },
            )
        )
        return started


class FlattenDeployment:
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

    async def execute(self, user_id: str, deployment_id: str) -> dict[str, Any]:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        flatten_fn = getattr(self._broker, "flatten_all", None)
        if flatten_fn is None:
            raise DeploymentConflict("Broker gateway does not support FLATTEN_ALL")

        now = self._clock.now()
        cmd_id = f"flatten:{dep.id}:{self._ids.new_id()[:8]}"
        res = await flatten_fn(
            user_id=user_id,
            account_ref=dep.account_ref,
            command_id=cmd_id,
            deployment_id=dep.id,
            symbol=dep.effective_broker_symbol,
            magic=dep.magic_number,
        )

        paused = dep.pause(now)
        if res.status in ("PENDING", "LEASED"):
            paused = Deployment(
                **{
                    **paused.__dict__,
                    "pending_commands": paused.pending_commands
                    + (
                        PendingCommandRef(
                            command_id=res.command_id,
                            broker_command_id=res.broker_command_id,
                            symbol=dep.effective_broker_symbol,
                            side="FLAT",
                            volume_lots=Decimal("0.01"),
                            action="FLATTEN_ALL",
                        ),
                    ),
                }
            )
        else:
            paused = Deployment(
                **{
                    **paused.__dict__,
                    "open_positions": (),
                    "position_states": (),
                }
            )

        await self._store.save_deployment(paused)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEMO_FLATTENED",
            payload={
                "command_id": res.command_id,
                "broker_command_id": res.broker_command_id,
                "symbol": dep.effective_broker_symbol,
                "magic_number": dep.magic_number,
                "status": res.status,
            },
            created_at=now,
        )
        await self._audit.record(
            AuditEventDraft(
                action="execution.demo_flattened",
                service="execution",
                resource_type="deployment",
                resource_id=dep.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "deployment_id": dep.id,
                    "command_id": res.command_id,
                    "magic_number": dep.magic_number,
                },
            )
        )
        return {
            "deployment": paused,
            "command_id": res.command_id,
            "broker_command_id": res.broker_command_id,
            "status": res.status,
        }


class GetDeploymentParity:
    def __init__(self, store: ExecutionStore, backtester: BacktesterGateway) -> None:
        self._store = store
        self._backtester = backtester

    async def execute(self, user_id: str, deployment_id: str) -> ParityDriftReport:
        dep = await self._store.get_deployment(user_id, deployment_id)
        if dep is None:
            raise DeploymentNotFound(f"Deployment {deployment_id} not found")

        baseline: BaselineMetrics | None = None
        if dep.baseline_backtest_run_id:
            run = await self._backtester.get_run(user_id, dep.baseline_backtest_run_id)
            if run is not None and run.get("metrics") is not None:
                m = run["metrics"]
                baseline = BaselineMetrics(
                    trades=int(m.get("total_trades", 0)),
                    win_rate_pct=Decimal(str(m.get("win_rate_pct", 0))),
                    avg_r=Decimal(str(m.get("avg_r") or 0)),
                    expectancy_r=Decimal(str(m.get("expectancy_r") or 0)),
                    profit_factor=Decimal(str(m.get("profit_factor") or 0)),
                    assumed_spread_points=Decimal(str(run.get("spread_points", 0))),
                    assumed_slippage_points=Decimal(str(run.get("slippage_points", 0))),
                    return_pct=Decimal(str(m.get("cagr_pct", 0))),
                    max_drawdown_pct=Decimal(str(m.get("max_drawdown_pct", 0))),
                )

        events = await self._store.list_events(user_id, deployment_id)
        orders_queued = 0
        orders_filled = 0
        samples: list[DemoTradeSample] = []
        for ev in events:
            if ev.event_type in ("ORDER_QUEUED", "ORDER_FILLED"):
                if ev.event_type == "ORDER_QUEUED":
                    orders_queued += 1
                else:
                    orders_filled += 1
                    if ev.payload.get("direct_fill"):
                        orders_queued += 1
            elif ev.event_type == "POSITION_CLOSED":
                pnl_raw = ev.payload.get("net_pnl_usd")
                if pnl_raw is not None:
                    r_raw = ev.payload.get("r_multiple")
                    sp_raw = ev.payload.get("spread_points")
                    sl_raw = ev.payload.get("slippage_points")
                    samples.append(
                        DemoTradeSample(
                            net_pnl_usd=Decimal(str(pnl_raw)),
                            r_multiple=None if r_raw is None else Decimal(str(r_raw)),
                            spread_points=None if sp_raw is None else Decimal(str(sp_raw)),
                            slippage_points=None if sl_raw is None else Decimal(str(sl_raw)),
                        )
                    )

        return compute_parity_drift(
            deployment_id=dep.id,
            baseline_backtest_run_id=dep.baseline_backtest_run_id,
            baseline=baseline,
            trades=samples,
            orders_queued=orders_queued,
            orders_filled=orders_filled,
            min_sample_trades=max(1, dep.min_paper_trades),
            unpriced_closures_count=len(dep.pending_settlements),
        )
