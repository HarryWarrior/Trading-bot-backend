"""Autonomous & stepped managed broker execution for BROKER_DEMO and LIVE (Spec 010/016/018 parity)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from execution_service.application.ports.execution_ports import (
    BrokerGateway,
    ExecutionStore,
    IdGenerator,
    MarketDataFeed,
    StrategyGateway,
)
from execution_service.domain.circuit_breaker import assess_data_quality_for_timeframe
from execution_service.domain.deployment import (
    Deployment,
    DeploymentMode,
    DeploymentStatus,
    PendingSettlement,
)
from execution_service.domain.errors import (
    AccountModeMismatch,
    BrokerAmbiguousTimeout,
    DomainError,
    MandateExpired,
    StaleMarketData,
)
from execution_service.domain.mandate import Mandate
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.position_manager import (
    PositionManagementState,
    evaluate_position_management,
)
from execution_service.domain.reconcile import ExpectedPositionView
from execution_service.domain.risk_guard import (
    ClampEvent,
    MarketConstraint,
    OrderRequest,
    evaluate_order_guard,
)
from execution_service.domain.sizing import (
    causal_atr,
    compute_order_volume,
    compute_sl_tp_prices,
    evaluate_execution_guards,
    resolve_pip_size,
    resolve_sl_tp_distances,
)
from trading_shared.audit import AuditEventDraft, AuditRecorder


def _money(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _count_inflight_opens(
    dep: Deployment, pending_cmds: list[PendingCommandRef] | None = None
) -> int:
    cmds = pending_cmds if pending_cmds is not None else dep.pending_commands
    return sum(1 for pc in cmds if pc.action == "OPEN_MARKET")


async def pause_live_siblings_and_disarm(
    *,
    store: ExecutionStore,
    broker: BrokerGateway,
    ids: IdGenerator,
    audit: AuditRecorder,
    user_id: str,
    account_ref: str,
    trigger_deployment_id: str,
    reason: str,
    now: datetime,
    audit_action: str = "execution.live_circuit_breaker_paused",
) -> None:
    """Disarm MT5 account and pause all active sibling LIVE deployments with manual resume required."""
    await broker.arm_account(user_id, account_ref, False)
    user_deps = await store.list_deployments(user_id)
    for sibling in user_deps:
        if (
            sibling.id == trigger_deployment_id
            or sibling.account_ref != account_ref
            or sibling.mode != DeploymentMode.LIVE
            or sibling.status != DeploymentStatus.LIVE_RUNNING
        ):
            continue
        paused_sib = replace(
            sibling.pause(now),
            requires_manual_resume=True,
            last_error=reason,
            runner_error=reason,
        )
        await store.save_deployment(paused_sib)
        await store.append_event(
            record_id=ids.new_id(),
            user_id=user_id,
            deployment_id=sibling.id,
            event_type="LIVE_CIRCUIT_BREAKER_PAUSED",
            payload={
                "reason": reason,
                "trigger_deployment_id": trigger_deployment_id,
                "account_ref": account_ref,
            },
            created_at=now,
        )
        await audit.record(
            AuditEventDraft(
                action=audit_action,
                service="execution",
                resource_type="deployment",
                resource_id=sibling.id,
                outcome="success",
                actor_role="system",
                user_id=user_id,
                metadata={
                    "deployment_id": sibling.id,
                    "trigger_deployment_id": trigger_deployment_id,
                    "account_ref": account_ref,
                    "reason": reason,
                    "requires_manual_resume": True,
                },
            )
        )


async def _pause_live_self_and_siblings(
    *,
    dep: Deployment,
    store: ExecutionStore,
    broker: BrokerGateway,
    ids: IdGenerator,
    audit: AuditRecorder,
    user_id: str,
    now: datetime,
    reason: str,
    event_type: str,
    audit_action: str,
    daily_loss: Decimal,
    daily_date: str,
    consec_losses: int,
    extra_payload: dict | None = None,
    audit_outcome: str = "success",
) -> Deployment:
    paused = replace(
        dep.pause(now),
        daily_realized_loss_usd=daily_loss,
        daily_loss_date=daily_date,
        consecutive_losses=consec_losses,
        requires_manual_resume=True,
        last_error=reason,
        runner_error=reason,
    )
    await store.save_deployment(paused)
    payload = {
        "reason": reason,
        "account_ref": dep.account_ref,
        "daily_realized_loss_usd": str(daily_loss),
        "consecutive_losses": consec_losses,
        "requires_manual_resume": True,
    }
    if extra_payload:
        payload.update(extra_payload)
    await store.append_event(
        record_id=ids.new_id(),
        user_id=user_id,
        deployment_id=dep.id,
        event_type=event_type,
        payload=payload,
        created_at=now,
    )
    await audit.record(
        AuditEventDraft(
            action=audit_action,
            service="execution",
            resource_type="deployment",
            resource_id=dep.id,
            outcome=audit_outcome,
            actor_role="system",
            user_id=user_id,
            metadata={
                "deployment_id": dep.id,
                "account_ref": dep.account_ref,
                "reason": reason,
                "requires_manual_resume": True,
                **(extra_payload or {}),
            },
        )
    )
    await pause_live_siblings_and_disarm(
        store=store,
        broker=broker,
        ids=ids,
        audit=audit,
        user_id=user_id,
        account_ref=dep.account_ref,
        trigger_deployment_id=dep.id,
        reason=f"Sibling deployment {dep.id} paused: {reason}",
        now=now,
        audit_action=audit_action,
    )
    return paused


async def step_managed_broker(
    *,
    dep: Deployment,
    user_id: str,
    now: datetime,
    store: ExecutionStore,
    strategies: StrategyGateway,
    feed: MarketDataFeed,
    broker: BrokerGateway,
    ids: IdGenerator,
    audit: AuditRecorder,
    journal_enabled: bool = False,
) -> tuple[Deployment, int, list[ClampEvent]]:
    """Run one managed broker tick for BROKER_DEMO or LIVE with full Spec 010/016/018 parity."""
    is_live = dep.mode == DeploymentMode.LIVE
    daily_date = now.astimezone(UTC).date().isoformat()
    daily_loss = (
        dep.daily_realized_loss_usd if dep.daily_loss_date == daily_date else Decimal("0.00")
    )
    consec_losses = dep.consecutive_losses

    mandate: Mandate | None = None
    if is_live:
        mandate = (
            await store.get_mandate(user_id, dep.active_mandate_id)
            if dep.active_mandate_id
            else None
        )
        if mandate is None or not mandate.is_active(now):
            reason = "Active un-expired Mandate is required for LIVE execution"
            await _pause_live_self_and_siblings(
                dep=dep,
                store=store,
                broker=broker,
                ids=ids,
                audit=audit,
                user_id=user_id,
                now=now,
                reason=reason,
                event_type="LIVE_CIRCUIT_BREAKER_PAUSED",
                audit_action="execution.live_circuit_breaker_paused",
                daily_loss=daily_loss,
                daily_date=daily_date,
                consec_losses=consec_losses,
                extra_payload={"code": "MANDATE_EXPIRED"},
                audit_outcome="denied",
            )
            raise MandateExpired(reason)

    expected_mode = mandate.expected_trade_mode if (is_live and mandate is not None) else "demo"
    account = await broker.get_account(user_id, dep.account_ref)
    actual_mode = None if account is None else account.trade_mode
    mode_invalid = account is None or actual_mode != expected_mode
    unlock_invalid = (
        is_live
        and expected_mode == "real"
        and account is not None
        and (not account.order_execution_enabled or not account.allow_real_execution)
    )
    if mode_invalid or unlock_invalid:
        if is_live:
            reason = (
                f"Account {dep.account_ref} has trade_mode={actual_mode!r}; expected {expected_mode!r}"
                if mode_invalid
                else f"Account {dep.account_ref} real execution lock active or orders disabled"
            )
            await _pause_live_self_and_siblings(
                dep=dep,
                store=store,
                broker=broker,
                ids=ids,
                audit=audit,
                user_id=user_id,
                now=now,
                reason=reason,
                event_type="LIVE_MODE_VIOLATION",
                audit_action="execution.live_mode_violation",
                daily_loss=daily_loss,
                daily_date=daily_date,
                consec_losses=consec_losses,
                extra_payload={
                    "actual_trade_mode": actual_mode,
                    "expected_trade_mode": expected_mode,
                },
                audit_outcome="denied",
            )
            raise AccountModeMismatch(reason)

        paused = replace(
            dep.pause(now),
            runner_error=f"Account trade_mode={actual_mode!r}; expected 'demo'",
        )
        await store.save_deployment(paused)
        await store.append_event(
            record_id=ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEMO_MODE_VIOLATION",
            payload={"account_ref": dep.account_ref, "actual_trade_mode": actual_mode},
            created_at=now,
        )
        await audit.record(
            AuditEventDraft(
                action="execution.demo_mode_violation",
                service="execution",
                resource_type="deployment",
                resource_id=dep.id,
                outcome="denied",
                actor_role="system",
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

    user_deps = await store.list_deployments(user_id)
    same_mode_siblings = [
        d
        for d in user_deps
        if d.account_ref == dep.account_ref and d.mode == dep.mode and d.id != dep.id
    ]
    sibling_daily_loss = sum(
        (d.daily_realized_loss_usd for d in same_mode_siblings if d.daily_loss_date == daily_date),
        Decimal("0.00"),
    )
    combined_daily_loss = daily_loss + sibling_daily_loss

    max_daily_loss = (
        mandate.max_daily_loss_usd
        if is_live and mandate is not None
        else (dep.demo_mandate.max_daily_loss_usd if dep.demo_mandate is not None else None)
    )
    max_consec_losses = (
        dep.live_max_consecutive_losses
        if is_live
        else (dep.demo_mandate.max_consecutive_losses if dep.demo_mandate is not None else None)
    )
    auto_pause = (
        True
        if is_live
        else (dep.demo_mandate.auto_pause_on_breach if dep.demo_mandate is not None else True)
    )

    daily_breached = max_daily_loss is not None and (
        daily_loss >= max_daily_loss or combined_daily_loss >= max_daily_loss
    )
    consec_breached = max_consec_losses is not None and consec_losses >= max_consec_losses
    if (daily_breached or consec_breached) and auto_pause:
        if is_live:
            reason = (
                f"LIVE daily loss limit breached ({combined_daily_loss} >= {max_daily_loss})"
                if daily_breached
                else f"LIVE consecutive loss limit breached ({consec_losses} >= {max_consec_losses})"
            )
            paused = await _pause_live_self_and_siblings(
                dep=dep,
                store=store,
                broker=broker,
                ids=ids,
                audit=audit,
                user_id=user_id,
                now=now,
                reason=reason,
                event_type="LIVE_CIRCUIT_BREAKER_PAUSED",
                audit_action="execution.live_circuit_breaker_paused",
                daily_loss=daily_loss,
                daily_date=daily_date,
                consec_losses=consec_losses,
                extra_payload={"combined_daily_loss_usd": str(combined_daily_loss)},
            )
            return paused, 0, []

        paused = replace(
            dep.pause(now),
            daily_realized_loss_usd=daily_loss,
            daily_loss_date=daily_date,
            last_error="DemoMandate loss/consecutive-loss limit breached",
            runner_error="DemoMandate loss/consecutive-loss limit breached",
        )
        await store.save_deployment(paused)
        await store.append_event(
            record_id=ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="DEMO_CIRCUIT_BREAKER_PAUSED",
            payload={
                "daily_realized_loss_usd": str(daily_loss),
                "combined_daily_loss_usd": str(combined_daily_loss),
                "consecutive_losses": consec_losses,
            },
            created_at=now,
        )
        await audit.record(
            AuditEventDraft(
                action="execution.demo_daily_loss_paused",
                service="execution",
                resource_type="deployment",
                resource_id=dep.id,
                outcome="success",
                actor_role="system",
                user_id=user_id,
                metadata={
                    "deployment_id": dep.id,
                    "daily_realized_loss_usd": str(daily_loss),
                    "combined_daily_loss_usd": str(combined_daily_loss),
                    "consecutive_losses": consec_losses,
                },
            )
        )
        return paused, 0, []

    broker_symbol = dep.effective_broker_symbol
    context = await feed.load_context(user_id, dep.account_ref, broker_symbol, dep.timeframe)
    dq = assess_data_quality_for_timeframe(
        latest_tick_time=context.quote.tick_time if context.quote is not None else None,
        latest_bar_time=context.bars[-1].time if context.bars else None,
        timeframe=dep.timeframe,
        now=now,
        market_open=context.quote.market_open if context.quote is not None else True,
    )
    if dq.market_closed:
        return dep, 0, []
    if dq.is_stale or not context.bars or context.quote is None:
        await store.append_event(
            record_id=ids.new_id(),
            user_id=user_id,
            deployment_id=dep.id,
            event_type="STALE_DATA",
            payload={"reason": dq.reason},
            created_at=now,
        )
        raise StaleMarketData(dq.reason)

    quote = context.quote
    latest_bar = context.bars[-1]
    atr_curr = causal_atr(context.bars, period=14)
    pip_size = resolve_pip_size(broker_symbol, quote.point, quote.pip_size)
    tick_size = (
        quote.tick_size if quote.tick_size is not None and quote.tick_size > 0 else quote.point
    )

    positions = list(dep.open_positions)
    pending_cmds = list(dep.pending_commands)
    pending_settlements = list(dep.pending_settlements)
    state_map: dict[int, PositionManagementState] = {
        ps.position_ticket: ps for ps in dep.position_states
    }
    paper_trades_count = dep.paper_trades_count
    clamps_all: list[ClampEvent] = []
    executed = 0

    # 1. Continuous position management (BE + ATR/R trailing) on every runner tick.
    modify_fn = getattr(broker, "modify_sl_tp", None)
    for idx, pos in enumerate(positions):
        ps = state_map.get(pos.position_ticket)
        if ps is None:
            init_dist = (
                abs(pos.entry_price - pos.sl)
                if pos.sl is not None and pos.entry_price > 0
                else None
            )
            ps = PositionManagementState(
                deployment_id=dep.id,
                position_ticket=pos.position_ticket,
                symbol=pos.symbol,
                side=pos.side,
                entry_price=pos.entry_price,
                initial_sl=pos.sl,
                initial_risk_dist=init_dist,
                current_sl=pos.sl,
                current_tp=pos.tp,
                tick_value=quote.tick_value,
                tick_size=tick_size,
                updated_at=now,
            )
            state_map[pos.position_ticket] = ps

        bar_for_be = (
            latest_bar if (ps.updated_at is None or latest_bar.time > ps.updated_at) else None
        )
        decision = evaluate_position_management(
            state=ps,
            risk_config=dep.risk_config,
            latest_bar=bar_for_be,
            atr_curr=atr_curr,
            quote=quote,
            pip_size=pip_size,
            now=now,
        )
        if decision.should_modify and modify_fn is not None:
            mod_cmd_id = f"mod:{dep.id}:{pos.position_ticket}:{decision.new_sl}"
            if any(pc.command_id == mod_cmd_id for pc in pending_cmds):
                continue
            res = await modify_fn(
                user_id=user_id,
                account_ref=dep.account_ref,
                command_id=mod_cmd_id,
                deployment_id=dep.id,
                position_ticket=pos.position_ticket,
                symbol=broker_symbol,
                sl=decision.new_sl,
                tp=decision.new_tp,
                magic=dep.magic_number,
            )
            if res.status == "ACKED_DONE":
                state_map[pos.position_ticket] = replace(
                    decision.updated_state, last_modify_command_id=mod_cmd_id
                )
                positions[idx] = replace(pos, sl=decision.new_sl, tp=decision.new_tp)
            else:
                # P2: Only commit current_sl/be_triggered upon ACKED_DONE.
                state_map[pos.position_ticket] = replace(ps, last_modify_command_id=mod_cmd_id)
                pending_cmds.append(
                    PendingCommandRef(
                        command_id=mod_cmd_id,
                        broker_command_id=res.broker_command_id,
                        symbol=broker_symbol,
                        side=pos.side,
                        volume_lots=pos.volume_lots,
                        sl=decision.new_sl,
                        tp=decision.new_tp,
                        action="MODIFY_SL_TP",
                        position_ticket=pos.position_ticket,
                    )
                )
            await store.append_event(
                record_id=ids.new_id(),
                user_id=user_id,
                deployment_id=dep.id,
                event_type="LIVE_SL_MODIFIED" if is_live else "DEMO_SL_MODIFIED",
                payload={
                    "position_ticket": pos.position_ticket,
                    "new_sl": str(decision.new_sl),
                    "reason": decision.reason,
                    "command_id": mod_cmd_id,
                    "status": res.status,
                },
                created_at=now,
            )
            await audit.record(
                AuditEventDraft(
                    action="execution.live_sl_modified"
                    if is_live
                    else "execution.demo_sl_modified",
                    service="execution",
                    resource_type="deployment",
                    resource_id=dep.id,
                    outcome="success",
                    actor_role="system",
                    user_id=user_id,
                    metadata={
                        "deployment_id": dep.id,
                        "position_ticket": pos.position_ticket,
                        "new_sl": str(decision.new_sl),
                        "reason": decision.reason,
                        "status": res.status,
                    },
                )
            )

    # 2. Closed-bar strategy evaluation: only once per new closed bar timestamp.
    last_eval = dep.last_evaluated_bar_time
    if last_eval is None or latest_bar.time > last_eval:
        intents = await strategies.evaluate(
            user_id,
            dep.strategy_id,
            dep.strategy_version_id,
            dep.effective_canonical_symbol,
            context.bars,
            positions,
        )
        last_eval = latest_bar.time
        bar_iso = latest_bar.time.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

        for intent in intents:
            side = intent.side.strip().upper()
            command_id = f"{dep.id}:{bar_iso}:{side}"
            if any(pc.command_id == command_id for pc in pending_cmds):
                continue
            try:
                if intent.action == "CLOSE_POSITION" and intent.position_ticket is not None:
                    closed_pos = next(
                        (p for p in positions if p.position_ticket == intent.position_ticket),
                        None,
                    )
                    res = await broker.close_position(
                        user_id=user_id,
                        account_ref=dep.account_ref,
                        command_id=command_id,
                        deployment_id=dep.id,
                        position_ticket=intent.position_ticket,
                        symbol=broker_symbol,
                        volume_lots=intent.volume_lots,
                        magic=dep.magic_number,
                    )
                    if res.status == "ACKED_DONE" or res.deal_ticket is not None:
                        positions = [
                            p for p in positions if p.position_ticket != intent.position_ticket
                        ]
                        closed_state = state_map.pop(intent.position_ticket, None)
                        if not is_live:
                            paper_trades_count += 1
                        if is_live or journal_enabled:
                            if closed_pos is not None and not any(
                                s.position_ticket == intent.position_ticket
                                for s in pending_settlements
                            ):
                                init_sl = (
                                    closed_state.initial_sl
                                    if closed_state is not None
                                    else closed_pos.sl
                                )
                                init_dist = (
                                    closed_state.initial_risk_dist
                                    if closed_state is not None
                                    else (
                                        abs(closed_pos.entry_price - init_sl)
                                        if init_sl is not None and closed_pos.entry_price > 0
                                        else None
                                    )
                                )
                                pending_settlements.append(
                                    PendingSettlement(
                                        position_ticket=closed_pos.position_ticket,
                                        initial_sl=init_sl,
                                        initial_risk_dist=init_dist,
                                        entry_price=closed_pos.entry_price,
                                        volume_lots=closed_pos.volume_lots,
                                        tick_value=(
                                            closed_state.tick_value
                                            if closed_state is not None
                                            and closed_state.tick_value is not None
                                            else quote.tick_value
                                        ),
                                        tick_size=(
                                            closed_state.tick_size
                                            if closed_state is not None
                                            and closed_state.tick_size is not None
                                            else tick_size
                                        ),
                                        side=closed_pos.side,
                                        symbol=closed_pos.symbol,
                                        closed_detected_at=now,
                                    )
                                )
                        else:
                            net_pnl_usd: Decimal | None = None
                            r_mult: Decimal | None = None
                            if closed_pos is not None and res.fill_price is not None:
                                diff = (
                                    res.fill_price - closed_pos.entry_price
                                    if closed_pos.side == "BUY"
                                    else closed_pos.entry_price - res.fill_price
                                )
                                tick_val = (
                                    quote.tick_value
                                    if quote.tick_value and quote.tick_value > 0
                                    else tick_size * quote.contract_size
                                )
                                if tick_size > 0:
                                    net_pnl_usd = _money(
                                        (diff / tick_size) * tick_val * closed_pos.volume_lots
                                    )
                                    if net_pnl_usd < 0:
                                        daily_loss += abs(net_pnl_usd)
                                        consec_losses += 1
                                    elif net_pnl_usd > 0:
                                        consec_losses = 0
                                    if (
                                        closed_state is not None
                                        and closed_state.initial_risk_dist
                                        and closed_state.initial_risk_dist > 0
                                    ):
                                        risk_usd = (
                                            (closed_state.initial_risk_dist / tick_size)
                                            * tick_val
                                            * closed_pos.volume_lots
                                        )
                                        if risk_usd > 0:
                                            r_mult = (net_pnl_usd / risk_usd).quantize(
                                                Decimal("0.0001")
                                            )
                            await store.append_event(
                                record_id=ids.new_id(),
                                user_id=user_id,
                                deployment_id=dep.id,
                                event_type="POSITION_CLOSED",
                                payload={
                                    "mode": dep.mode.value,
                                    "command_id": command_id,
                                    "position_ticket": intent.position_ticket,
                                    "fill_price": str(res.fill_price) if res.fill_price else None,
                                    "net_pnl_usd": str(net_pnl_usd)
                                    if net_pnl_usd is not None
                                    else None,
                                    "r_multiple": str(r_mult) if r_mult is not None else None,
                                },
                                created_at=now,
                            )
                    else:
                        pending_cmds.append(
                            PendingCommandRef(
                                command_id=command_id,
                                broker_command_id=res.broker_command_id,
                                symbol=broker_symbol,
                                side=side,
                                volume_lots=intent.volume_lots,
                                action="CLOSE_POSITION",
                                position_ticket=intent.position_ticket,
                            )
                        )
                    executed += 1
                elif intent.action == "OPEN_MARKET":
                    max_open = (
                        mandate.max_open_positions
                        if is_live and mandate is not None
                        else (
                            dep.demo_mandate.max_open_positions
                            if dep.demo_mandate is not None
                            else None
                        )
                    )
                    if max_open is not None:
                        sibling_open = sum(
                            len(d.open_positions) + _count_inflight_opens(d)
                            for d in same_mode_siblings
                        )
                        self_open = len(positions) + _count_inflight_opens(dep, pending_cmds)
                        if sibling_open + self_open >= max_open:
                            await store.append_event(
                                record_id=ids.new_id(),
                                user_id=user_id,
                                deployment_id=dep.id,
                                event_type="MAX_POSITIONS_BLOCKED",
                                payload={
                                    "combined_open": sibling_open + self_open,
                                    "max_open_positions": max_open,
                                },
                                created_at=now,
                            )
                            continue

                    entry_ref = quote.ask if side == "BUY" else quote.bid
                    fallback_sl_dist = abs(entry_ref - intent.sl) if intent.sl is not None else None
                    fallback_tp_dist = abs(intent.tp - entry_ref) if intent.tp is not None else None
                    sl_dist, tp_dist = resolve_sl_tp_distances(
                        dep.risk_config,
                        atr=atr_curr,
                        pip_size=pip_size,
                        fallback_sl_dist=fallback_sl_dist,
                        fallback_tp_dist=fallback_tp_dist,
                    )

                    guard_res = evaluate_execution_guards(
                        dep.execution_guards,
                        quote=quote,
                        bar_time=latest_bar.time,
                        sl_distance=sl_dist,
                        pip_size=pip_size,
                    )
                    if not guard_res.allowed:
                        await store.append_event(
                            record_id=ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="GUARD_BLOCKED",
                            payload={
                                "reason": guard_res.reason,
                                "spread_pips": str(guard_res.spread_pips),
                            },
                            created_at=now,
                        )
                        continue

                    max_lots = (
                        None
                        if is_live and mandate is not None
                        else (
                            dep.demo_mandate.max_position_lots
                            if dep.demo_mandate is not None
                            else None
                        )
                    )
                    effective_override = False if is_live else dep.allow_min_lot_floor_override
                    vol_res = compute_order_volume(
                        dep.risk_config,
                        quote=quote,
                        account_equity=account.equity,
                        sl_distance=sl_dist,
                        fallback_lots=intent.volume_lots,
                        max_position_lots=max_lots,
                        allow_min_lot_floor_override=effective_override,
                        require_tick_value=(is_live and expected_mode == "real"),
                    )
                    if vol_res.status != "OK" or vol_res.volume_lots is None:
                        await store.append_event(
                            record_id=ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type=vol_res.status,
                            payload={"reason": vol_res.reason},
                            created_at=now,
                        )
                        continue

                    order_lots = vol_res.volume_lots
                    if is_live and mandate is not None:
                        sym_for_guard = (
                            broker_symbol.upper()
                            if broker_symbol.upper() in mandate.allowed_symbols
                            else dep.effective_canonical_symbol.upper()
                        )
                        sibling_open = sum(
                            len(d.open_positions) + _count_inflight_opens(d)
                            for d in same_mode_siblings
                        )
                        self_open = len(positions) + _count_inflight_opens(dep, pending_cmds)
                        order_lots, clamps = evaluate_order_guard(
                            order=OrderRequest(
                                symbol=sym_for_guard,
                                side=side,
                                volume_lots=order_lots,
                                reduce_only=intent.reduce_only,
                            ),
                            mandate=mandate,
                            constraint=MarketConstraint(
                                volume_min=quote.volume_min,
                                volume_step=quote.volume_step,
                                volume_max=quote.volume_max,
                            ),
                            now=now,
                            daily_realized_loss_usd=combined_daily_loss,
                            open_positions_count=sibling_open + self_open,
                            actual_trade_mode=actual_mode,
                            market_open=quote.market_open,
                            data_quality_stale=dq.is_stale,
                            kill_switch_active=False,
                        )
                        for cl in clamps:
                            clamps_all.append(cl)
                            await store.append_event(
                                record_id=ids.new_id(),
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

                    sl_px, tp_px = compute_sl_tp_prices(
                        side=side,
                        entry_price=entry_ref,
                        sl_distance=sl_dist,
                        tp_distance=tp_dist,
                        tick_size=tick_size,
                    )
                    res = await broker.place_market_order(
                        user_id=user_id,
                        account_ref=dep.account_ref,
                        command_id=command_id,
                        deployment_id=dep.id,
                        symbol=broker_symbol,
                        side=side,
                        volume_lots=order_lots,
                        sl=sl_px,
                        tp=tp_px,
                        magic=dep.magic_number,
                    )
                    await audit.record(
                        AuditEventDraft(
                            action=(
                                "execution.live_order_queued"
                                if is_live
                                else "execution.demo_order_queued"
                            ),
                            service="execution",
                            resource_type="deployment",
                            resource_id=dep.id,
                            outcome="success",
                            actor_role="system",
                            user_id=user_id,
                            metadata={
                                "deployment_id": dep.id,
                                "command_id": command_id,
                                "symbol": broker_symbol,
                                "side": side,
                                "volume_lots": str(order_lots),
                                "magic_number": dep.magic_number,
                            },
                        )
                    )
                    if res.position_ticket is not None:
                        fill_px = res.fill_price or entry_ref
                        positions.append(
                            ExpectedPositionView(
                                position_ticket=res.position_ticket,
                                symbol=broker_symbol,
                                side=side,
                                volume_lots=order_lots,
                                entry_price=fill_px,
                                sl=sl_px,
                                tp=tp_px,
                            )
                        )
                        state_map[res.position_ticket] = PositionManagementState(
                            deployment_id=dep.id,
                            position_ticket=res.position_ticket,
                            symbol=broker_symbol,
                            side=side,
                            entry_price=fill_px,
                            initial_sl=sl_px,
                            initial_risk_dist=sl_dist,
                            current_sl=sl_px,
                            current_tp=tp_px,
                            tick_value=quote.tick_value,
                            tick_size=tick_size,
                            updated_at=now,
                        )
                        await store.append_event(
                            record_id=ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="ORDER_FILLED",
                            payload={
                                "mode": dep.mode.value,
                                "command_id": command_id,
                                "position_ticket": res.position_ticket,
                                "side": side,
                                "volume_lots": str(order_lots),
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
                                side=side,
                                volume_lots=order_lots,
                                sl=sl_px,
                                tp=tp_px,
                                action="OPEN_MARKET",
                            )
                        )
                        await store.append_event(
                            record_id=ids.new_id(),
                            user_id=user_id,
                            deployment_id=dep.id,
                            event_type="ORDER_QUEUED",
                            payload={
                                "mode": dep.mode.value,
                                "command_id": command_id,
                                "broker_command_id": res.broker_command_id,
                                "side": side,
                                "volume_lots": str(order_lots),
                            },
                            created_at=now,
                        )
                    executed += 1
            except BrokerAmbiguousTimeout as exc:
                reconciling = replace(
                    dep.mark_reconciling(str(exc), now, mismatch=False),
                    circuit_breaker=dep.circuit_breaker.record_failure(now),
                    open_positions=tuple(positions),
                    position_states=tuple(state_map.values()),
                    pending_commands=tuple(pending_cmds),
                    pending_settlements=tuple(pending_settlements),
                    requires_manual_resume=(True if is_live else dep.requires_manual_resume),
                )
                await store.save_deployment(reconciling)
                await store.append_event(
                    record_id=ids.new_id(),
                    user_id=user_id,
                    deployment_id=dep.id,
                    event_type="AMBIGUOUS_TIMEOUT",
                    payload={"command_id": command_id, "error": str(exc)},
                    created_at=now,
                )
                if is_live:
                    await pause_live_siblings_and_disarm(
                        store=store,
                        broker=broker,
                        ids=ids,
                        audit=audit,
                        user_id=user_id,
                        account_ref=dep.account_ref,
                        trigger_deployment_id=dep.id,
                        reason=f"Ambiguous broker timeout: {exc}",
                        now=now,
                    )
                return reconciling, executed, clamps_all
            except DomainError as exc:
                await store.append_event(
                    record_id=ids.new_id(),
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
        position_states=tuple(state_map.values()),
        pending_commands=tuple(pending_cmds),
        pending_settlements=tuple(pending_settlements),
        paper_trades_count=paper_trades_count,
        daily_realized_loss_usd=daily_loss,
        daily_loss_date=daily_date,
        consecutive_losses=consec_losses,
        last_bar_time=latest_bar.time,
        last_evaluated_bar_time=last_eval,
        last_managed_at=now,
        runner_error=None,
        circuit_breaker=dep.circuit_breaker.record_success(),
        updated_at=now,
    )
    await store.save_deployment(updated)
    return updated, executed, clamps_all


async def step_broker_demo(
    *,
    dep: Deployment,
    user_id: str,
    now: datetime,
    store: ExecutionStore,
    strategies: StrategyGateway,
    feed: MarketDataFeed,
    broker: BrokerGateway,
    ids: IdGenerator,
    audit: AuditRecorder,
) -> tuple[Deployment, int, list[ClampEvent]]:
    """Backward-compatible wrapper delegating broker_demo ticks to step_managed_broker."""
    return await step_managed_broker(
        dep=dep,
        user_id=user_id,
        now=now,
        store=store,
        strategies=strategies,
        feed=feed,
        broker=broker,
        ids=ids,
        audit=audit,
    )
