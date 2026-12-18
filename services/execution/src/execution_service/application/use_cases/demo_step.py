"""Autonomous & stepped broker_demo execution helper (Spec 010 parity + continuous SL)."""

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
from execution_service.domain.deployment import Deployment, DeploymentMode
from execution_service.domain.errors import (
    AccountModeMismatch,
    BrokerAmbiguousTimeout,
    DomainError,
    StaleMarketData,
)
from execution_service.domain.models import PendingCommandRef
from execution_service.domain.position_manager import (
    PositionManagementState,
    evaluate_position_management,
)
from execution_service.domain.reconcile import ExpectedPositionView
from execution_service.domain.risk_guard import ClampEvent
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
    """Run one broker_demo tick: mode lock, limits, continuous SL management, closed-bar entry."""
    account = await broker.get_account(user_id, dep.account_ref)
    actual_mode = None if account is None else account.trade_mode
    if account is None or actual_mode != "demo":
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

    daily_date = now.date().isoformat()
    daily_loss = (
        dep.daily_realized_loss_usd if dep.daily_loss_date == daily_date else Decimal("0.00")
    )
    consec_losses = dep.consecutive_losses
    if dep.demo_mandate is not None and (
        daily_loss >= dep.demo_mandate.max_daily_loss_usd
        or consec_losses >= dep.demo_mandate.max_consecutive_losses
    ):
        if dep.demo_mandate.auto_pause_on_breach:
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
    state_map: dict[int, PositionManagementState] = {
        ps.position_ticket: ps for ps in dep.position_states
    }
    paper_trades_count = dep.paper_trades_count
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
            state_map[pos.position_ticket] = replace(
                decision.updated_state, last_modify_command_id=mod_cmd_id
            )
            if res.status == "ACKED_DONE":
                positions[idx] = replace(pos, sl=decision.new_sl, tp=decision.new_tp)
            else:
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
                event_type="DEMO_SL_MODIFIED",
                payload={
                    "position_ticket": pos.position_ticket,
                    "new_sl": str(decision.new_sl),
                    "reason": decision.reason,
                    "command_id": mod_cmd_id,
                },
                created_at=now,
            )
            await audit.record(
                AuditEventDraft(
                    action="execution.demo_sl_modified",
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
                        paper_trades_count += 1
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
                                else:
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
                    # D3: Enforce combined max_open_positions across active broker_demo bots on account.
                    if dep.demo_mandate is not None:
                        user_deps = await store.list_deployments(user_id)
                        sibling_open = sum(
                            len(d.open_positions)
                            for d in user_deps
                            if d.account_ref == dep.account_ref
                            and d.mode == DeploymentMode.BROKER_DEMO
                            and d.id != dep.id
                        )
                        if sibling_open + len(positions) >= dep.demo_mandate.max_open_positions:
                            await store.append_event(
                                record_id=ids.new_id(),
                                user_id=user_id,
                                deployment_id=dep.id,
                                event_type="MAX_POSITIONS_BLOCKED",
                                payload={
                                    "combined_open": sibling_open + len(positions),
                                    "max_open_positions": dep.demo_mandate.max_open_positions,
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
                        dep.demo_mandate.max_position_lots if dep.demo_mandate is not None else None
                    )
                    vol_res = compute_order_volume(
                        dep.risk_config,
                        quote=quote,
                        account_equity=account.equity,
                        sl_distance=sl_dist,
                        fallback_lots=intent.volume_lots,
                        max_position_lots=max_lots,
                        allow_min_lot_floor_override=dep.allow_min_lot_floor_override,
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
                        volume_lots=vol_res.volume_lots,
                        sl=sl_px,
                        tp=tp_px,
                        magic=dep.magic_number,
                    )
                    await audit.record(
                        AuditEventDraft(
                            action="execution.demo_order_queued",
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
                                "volume_lots": str(vol_res.volume_lots),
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
                                volume_lots=vol_res.volume_lots,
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
                                "volume_lots": str(vol_res.volume_lots),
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
                                volume_lots=vol_res.volume_lots,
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
                                "volume_lots": str(vol_res.volume_lots),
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
                return reconciling, executed, []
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
    return updated, executed, []
