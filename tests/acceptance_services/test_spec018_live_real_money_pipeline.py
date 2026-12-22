"""Cross-service acceptance suite for Spec 018 (Spec 016 Phase 2):
Real-money LIVE execution, cross-account promotion, immutable legal disclaimer,
real journal PnL/R settlement, sibling pause + strict no-auto-resume, and manual resume-live.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import jwt

from execution_service.domain.deployment import DeploymentMode, DeploymentStatus

from .harness import (
    AUDIT,
    BACKTESTER,
    BRIDGE,
    EXECUTION,
    JOURNAL,
    SECRET,
    SERVICE_KEY,
    STRATEGIES,
    Stack,
)

DEMO_ACCOUNT = {"account_login": 5039901, "server": "MetaQuotes-Demo"}
DEMO_REF = "5039901@MetaQuotes-Demo"

REAL_ACCOUNT = {"account_login": 9001100, "server": "RealBroker-Live"}
REAL_REF = "9001100@RealBroker-Live"


def _ea_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _build_ohlcv_csv(
    start: datetime, count: int, *, step_minutes: int, base: float, step_px: float
) -> str:
    rows = ["time,open,high,low,close,volume,spread_points"]
    price = base
    for i in range(count):
        t = start + timedelta(minutes=step_minutes * i)
        if i >= count - 4:
            delta = step_px * 3 if i >= count - 2 else -step_px * 2
        else:
            delta = step_px if (i // 6) % 2 == 0 else -step_px * 0.7
        op = price
        cl = max(0.5, op + delta)
        hi = max(op, cl) + abs(step_px) * 1.5
        lo = min(op, cl) - abs(step_px) * 1.5
        rows.append(
            f"{t.strftime('%Y-%m-%dT%H:%M:%SZ')},{op:.5f},{hi:.5f},{lo:.5f},{cl:.5f},120,10"
        )
        price = cl
    return "\n".join(rows)


def _bars_from_csv(csv_text: str, symbol: str, timeframe: str) -> list[dict]:
    out = []
    for line in csv_text.splitlines()[1:]:
        t, op, hi, lo, cl, vol, sp = line.split(",")
        out.append(
            {
                "symbol": symbol,
                "timeframe": timeframe,
                "time": t,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "tick_volume": int(vol),
                "spread_points": int(sp),
            }
        )
    return out


async def test_spec018_live_real_money_full_pipeline(stack: Stack):
    alice = await stack.register()
    bob = await stack.register()
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    # 1. Connect EA v2.1 token with demo account and real account (initially locked!)
    tok_resp = await stack.bridge.post(
        f"{BRIDGE}/tokens", json={"name": "Spec018 EA"}, headers=alice.headers
    )
    assert tok_resp.status_code == 201
    ea_token = tok_resp.json()["data"]["plaintext_token"]

    await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            **DEMO_ACCOUNT,
            "balance": "5000.00",
            "equity": "5000.00",
            "trade_mode": "demo",
            "margin_mode": "hedging",
            "order_execution_enabled": True,
            "allow_real_execution": False,
        },
        headers=_ea_headers(ea_token),
    )
    await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            **REAL_ACCOUNT,
            "balance": "5000.00",
            "equity": "5000.00",
            "trade_mode": "real",
            "margin_mode": "hedging",
            "order_execution_enabled": True,
            "allow_real_execution": False,  # Locked initially
        },
        headers=_ea_headers(ea_token),
    )

    gold_csv = _build_ohlcv_csv(
        now - timedelta(hours=60), 60, step_minutes=60, base=2650.00, step_px=2.50
    )

    # Push GOLD bars to demo and GOLD.pro bars to real
    await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **DEMO_ACCOUNT,
            "candles": _bars_from_csv(gold_csv, "GOLD", "H1"),
            "quotes": [
                {
                    "symbol": "GOLD",
                    "bid": "2665.00",
                    "ask": "2665.25",
                    "spread_points": 25,
                    "point": "0.01",
                    "contract_size": "100",
                    "tick_size": "0.01",
                    "tick_value": "1.00",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "stops_level": 5,
                    "freeze_level": 0,
                    "market_open": True,
                    "tick_time": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            ],
        },
        headers=_ea_headers(ea_token),
    )
    await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **REAL_ACCOUNT,
            "candles": _bars_from_csv(gold_csv, "GOLD.pro", "H1"),
            "quotes": [
                {
                    "symbol": "GOLD.pro",
                    "bid": "2665.00",
                    "ask": "2665.25",
                    "spread_points": 25,
                    "point": "0.01",
                    "contract_size": "100",
                    "tick_size": "0.01",
                    "tick_value": "1.00",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "stops_level": 5,
                    "freeze_level": 0,
                    "market_open": True,
                    "tick_time": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            ],
        },
        headers=_ea_headers(ea_token),
    )

    # 2. Import candles, create template strategy, run baseline backtest
    imp = await stack.backtester.post(
        f"{BACKTESTER}/candles/import",
        json={"symbol": "XAUUSD", "timeframe": "H1", "csv_content": gold_csv},
        headers=alice.headers,
    )
    assert imp.status_code == 201

    strat = await stack.strategies.post(
        f"{STRATEGIES}",
        json={
            "name": "Spec018 Gold Trend",
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 3, "slow_period": 8, "atr_period": 5},
        },
        headers=alice.headers,
    )
    assert strat.status_code == 201
    strat_id = strat.json()["data"]["strategy"]["id"]
    ver_id = strat.json()["data"]["version"]["id"]

    bt = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "initial_balance": "5000.00",
            "risk_config": {
                "sl_mode": "pips",
                "sl_pips": 500,
                "tp_mode": "rr_multiple",
                "target_rr": 2.0,
                "sizing_mode": "risk_usd_fixed",
                "risk_usd": 50.0,
                "be_trigger_r": 1.0,
                "be_offset_pips": 10.0,
                "trail_mode": "atr",
                "trail_atr_mult": 1.0,
            },
            "execution_guards": {"max_spread_to_sl_ratio": 0.25},
            "validation_config": {
                "validation_mode": "is_oos_split",
                "oos_ratio": 0.30,
                "benchmark_config": {"include_buy_and_hold": True, "random_trials": 50},
            },
            "run_sync": True,
        },
        headers=alice.headers,
    )
    assert bt.status_code == 201, bt.text
    bt_run = bt.json()["data"]["run"]
    run_id = bt_run["id"]
    bt_metrics = bt_run["metrics"]

    # 3. Create broker_demo deployment from backtest (min_paper_trades=1)
    dep_resp = await stack.execution.post(
        f"{EXECUTION}/deployments/from-backtest/{run_id}",
        json={
            "account_ref": DEMO_REF,
            "broker_symbol": "GOLD",
            "min_paper_trades": 1,
        },
        headers=alice.headers,
    )
    assert dep_resp.status_code == 201
    dep_id = dep_resp.json()["data"]["deployment"]["id"]
    orig_magic = dep_resp.json()["data"]["deployment"]["magic_number"]

    start_demo = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/start-broker-demo",
        json={
            "max_daily_loss_usd": "300.00",
            "max_position_lots": "2.00",
            "max_open_positions": 2,
            "max_consecutive_losses": 5,
        },
        headers=alice.headers,
    )
    assert start_demo.status_code == 200

    # 4. Fetch canonical legal risk disclaimer & verify 403 sandbox
    disc_resp = await stack.execution.get(f"{EXECUTION}/live-disclaimer", headers=alice.headers)
    assert disc_resp.status_code == 200
    disc = disc_resp.json()["data"]
    assert disc["version"] == "2026-12-v1"
    clause_keys = [c["key"] for c in disc["required_clauses"]]
    assert len(clause_keys) == 4

    sandbox_token = jwt.encode(
        {
            "sub": alice.user_id,
            "email": alice.email,
            "role": alice.role,
            "account_kind": "discovery_sandbox",
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=15),
        },
        SECRET,
        algorithm="HS256",
    )
    assert (
        await stack.execution.get(
            f"{EXECUTION}/live-disclaimer", headers={"Authorization": f"Bearer {sandbox_token}"}
        )
    ).status_code == 403

    # 5. Live preflight fails before demo trades & while EA is locked
    pf_early = await stack.execution.get(
        f"{EXECUTION}/deployments/{dep_id}/live-preflight",
        params={"target_account_ref": REAL_REF, "target_broker_symbol": "GOLD.pro"},
        headers=alice.headers,
    )
    assert pf_early.status_code == 200
    pf_data = pf_early.json()["data"]
    assert pf_data["ready"] is False
    assert isinstance(pf_data["checks"], list)
    assert len(pf_data["checks"]) == 8
    checks_map = {c["key"]: c["passed"] for c in pf_data["checks"]}
    assert checks_map["trade_mode_is_real"] is True
    assert checks_map["ea_real_execution_unlocked"] is False
    assert checks_map["demo_gate_and_parity_passed"] is False

    # Seed 2 completed broker_demo trades aligned with the real baseline metrics so parity is in_sync
    store = stack.execution_app.state.container.store  # type: ignore[attr-defined]
    dep_obj = await store.get_deployment(alice.user_id, dep_id)
    assert dep_obj is not None
    await store.save_deployment(replace(dep_obj, paper_trades_count=1))
    bt_wr = Decimal(str(bt_metrics.get("win_rate_pct", 50)))
    bt_exp = Decimal(str(bt_metrics.get("expectancy_r") or 0))
    bt_spread = Decimal(str(bt_run.get("spread_points", 10)))
    bt_slip = Decimal(str(bt_run.get("slippage_points", 0)))
    # Seed 10 closed samples if win rate is fractional, otherwise match win_rate & expectancy directly
    sample_count = 10
    win_count = max(0, min(sample_count, int(round(float(bt_wr) / 10.0))))
    for idx in range(sample_count):
        await store.append_event(
            record_id=f"ev-demo-q-{idx}",
            user_id=alice.user_id,
            deployment_id=dep_id,
            event_type="ORDER_QUEUED",
            payload={"command_id": f"demo-c-{idx}"},
            created_at=now,
        )
        await store.append_event(
            record_id=f"ev-demo-f-{idx}",
            user_id=alice.user_id,
            deployment_id=dep_id,
            event_type="ORDER_FILLED",
            payload={"command_id": f"demo-c-{idx}", "position_ticket": 550 + idx},
            created_at=now,
        )
        await store.append_event(
            record_id=f"ev-demo-c-{idx}",
            user_id=alice.user_id,
            deployment_id=dep_id,
            event_type="POSITION_CLOSED",
            payload={
                "command_id": f"demo-c-{idx}",
                "position_ticket": 550 + idx,
                "net_pnl_usd": "50.00" if idx < win_count else "-50.00",
                "r_multiple": str(bt_exp),
                "spread_points": str(bt_spread),
                "slippage_points": str(bt_slip),
            },
            created_at=now,
        )

    promote_payload = {
        "expected_trade_mode": "real",
        "target_account_ref": REAL_REF,
        "target_broker_symbol": "GOLD.pro",
        "max_daily_loss_usd": "100.00",
        "max_position_lots": "1.00",
        "max_open_positions": 2,
        "max_consecutive_losses": 3,
        "allowed_symbols": ["GOLD.pro", "XAUUSD"],
        "expires_at": (now + timedelta(days=7)).isoformat().replace("+00:00", "Z"),
        "consent_phrase": f"LIVE {REAL_REF}",
    }
    valid_disc = {
        "disclaimer_version": disc["version"],
        "disclaimer_sha256": disc["sha256"],
        "accepted_clauses": clause_keys,
        "acknowledged_account_ref": REAL_REF,
    }

    # 6. Negative paths: 400 missing disclaimer, 409 stale hash, 409 locked EA
    r400 = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json=promote_payload,
        headers=alice.headers,
    )
    assert r400.status_code == 400
    assert r400.json()["error"]["code"] == "RISK_DISCLAIMER_REQUIRED"

    r_stale = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={
            **promote_payload,
            "disclaimer_acceptance": {**valid_disc, "disclaimer_sha256": "0" * 64},
        },
        headers=alice.headers,
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "DISCLAIMER_VERSION_MISMATCH"

    r_locked = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={**promote_payload, "disclaimer_acceptance": valid_disc},
        headers=alice.headers,
    )
    assert r_locked.status_code == 409
    assert r_locked.json()["error"]["code"] == "LIVE_PREFLIGHT_FAILED"

    # Unlock real execution on EA heartbeat
    await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            **REAL_ACCOUNT,
            "balance": "5000.00",
            "equity": "5000.00",
            "trade_mode": "real",
            "margin_mode": "hedging",
            "order_execution_enabled": True,
            "allow_real_execution": True,
        },
        headers=_ea_headers(ea_token),
    )

    # 7. Cross-account Demo -> Real promotion succeeds!
    ok_prom = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={**promote_payload, "disclaimer_acceptance": valid_disc},
        headers=alice.headers,
    )
    assert ok_prom.status_code == 200, ok_prom.text
    live_dep = ok_prom.json()["data"]["deployment"]
    assert live_dep["mode"] == "live"
    assert live_dep["status"] == "live_running"
    assert live_dep["source_demo_account_ref"] == DEMO_REF
    assert live_dep["account_ref"] == REAL_REF
    assert live_dep["broker_symbol"] == "GOLD.PRO"
    assert live_dep["magic_number"] == orig_magic
    assert live_dep["live_disclaimer_version"] == "2026-12-v1"
    assert live_dep["requires_manual_resume"] is False

    # 8. Autonomous LIVE runner tick -> closed-bar order queued & deduplicated
    runner = stack.execution_app.state.container.runner_loop  # type: ignore[attr-defined]
    stepped = await runner.run_once()
    assert stepped == 1
    cmds = (
        await stack.bridge.get(
            f"{BRIDGE}/commands",
            params={"account_ref": REAL_REF, "deployment_id": dep_id},
            headers=alice.headers,
        )
    ).json()["data"]["items"]
    assert len(cmds) == 1
    assert cmds[0]["symbol"] == "GOLD.PRO"
    assert cmds[0]["magic"] == orig_magic

    # Same closed bar -> no duplicate
    await runner.run_once()
    cmds_after = (
        await stack.bridge.get(
            f"{BRIDGE}/commands",
            params={"account_ref": REAL_REF, "deployment_id": dep_id},
            headers=alice.headers,
        )
    ).json()["data"]["items"]
    assert len(cmds_after) == 1

    # EA acks OPEN_MARKET fill + reports open position
    ea_cmd = (
        await stack.bridge.get(
            f"{BRIDGE}/commands/next", params=REAL_ACCOUNT, headers=_ea_headers(ea_token)
        )
    ).json()["data"]["command"]
    assert ea_cmd is not None
    live_ticket = 91001
    await stack.bridge.post(
        f"{BRIDGE}/commands/{ea_cmd['id']}/ack",
        json={
            "outcome": "done",
            "retcode": 10009,
            "message": "TRADE_RETCODE_DONE",
            "deal_ticket": 92001,
            "position_ticket": live_ticket,
            "fill_price": "2665.25",
        },
        headers=_ea_headers(ea_token),
    )
    await stack.bridge.post(
        f"{BRIDGE}/ingest/positions",
        json={
            **REAL_ACCOUNT,
            "positions": [
                {
                    "ticket": live_ticket,
                    "symbol": "GOLD.PRO",
                    "side": ea_cmd["side"],
                    "volume_lots": str(ea_cmd["volume_lots"]),
                    "open_price": "2665.25",
                    "sl": str(ea_cmd["sl"]),
                    "tp": str(ea_cmd["tp"]),
                    "profit": "0.00",
                    "magic": orig_magic,
                    "comment": f"TB:{ea_cmd['command_id'][:20]}",
                    "opened_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            ],
        },
        headers=_ea_headers(ea_token),
    )

    # Create a sibling LIVE deployment on the same real account to verify sibling pause
    sib_obj = replace(
        await store.get_deployment(alice.user_id, dep_id),  # type: ignore[arg-type]
        id="dep-live-sibling",
        name="Sibling Live",
        magic_number=orig_magic + 7,
        open_positions=(),
        position_states=(),
        pending_commands=(),
        status=DeploymentStatus.LIVE_RUNNING,
        mode=DeploymentMode.LIVE,
        requires_manual_resume=False,
    )
    await store.create_deployment(sib_obj)

    # 9. Broker SL closes position 91001 with -$120.00 loss (exceeds max_daily_loss_usd=100.00!)
    close_now = datetime.now(UTC)
    ing_deals = await stack.journal.post(
        f"{JOURNAL}/ingest/deals",
        json={
            "user_id": alice.user_id,
            "account_ref": REAL_REF,
            "deals": [
                {
                    "ticket": 991001,
                    "position_id": live_ticket,
                    "time": (close_now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
                    "type": 0,
                    "entry": 0,
                    "symbol": "GOLD.PRO",
                    "volume": str(ea_cmd["volume_lots"]),
                    "price": "2665.25",
                    "commission": "0",
                    "swap": "0",
                    "profit": "0",
                    "sl": str(ea_cmd["sl"]),
                    "tp": str(ea_cmd["tp"]),
                },
                {
                    "ticket": 991002,
                    "position_id": live_ticket,
                    "time": close_now.isoformat().replace("+00:00", "Z"),
                    "type": 1,
                    "entry": 1,
                    "symbol": "GOLD.PRO",
                    "volume": str(ea_cmd["volume_lots"]),
                    "price": "2655.00",
                    "commission": "-2.00",
                    "swap": "0",
                    "fee": "0",
                    "profit": "-118.00",
                    "comment": "sl hit",
                },
            ],
        },
        headers={"X-Service-Key": SERVICE_KEY},
    )
    assert ing_deals.status_code == 200

    # Empty positions report -> runner reconciles -> settles real -$120.00 from journal -> breaches limit -> pauses BOTH!
    await stack.bridge.post(
        f"{BRIDGE}/ingest/positions",
        json={**REAL_ACCOUNT, "positions": []},
        headers=_ea_headers(ea_token),
    )
    await runner.run_once()

    d_after = await store.get_deployment(alice.user_id, dep_id)
    sib_after = await store.get_deployment(alice.user_id, "dep-live-sibling")
    assert d_after is not None
    assert d_after.daily_realized_loss_usd == Decimal("120.00")
    assert d_after.status == DeploymentStatus.PAUSED
    assert d_after.requires_manual_resume is True
    assert sib_after is not None
    assert sib_after.status == DeploymentStatus.PAUSED
    assert sib_after.requires_manual_resume is True

    # Runner MUST NOT auto-resume
    assert await runner.run_once() == 0

    # 10. Verify cross-tenant 404 & audit events & HALT
    assert (
        await stack.execution.post(
            f"{EXECUTION}/deployments/{dep_id}/resume-live", headers=bob.headers
        )
    ).status_code == 404

    audit_actions = {
        ev["action"]
        for ev in (await stack.audit.get(f"{AUDIT}/events", headers=alice.headers)).json()["data"][
            "items"
        ]
    }
    assert "execution.live_disclaimer_accepted" in audit_actions
    assert "execution.live_circuit_breaker_paused" in audit_actions

    # HALT marks halted & requires_manual_resume=True
    halt_resp = await stack.execution.post(
        f"{EXECUTION}/kill-switch/halt", json={"reason": "E2E halt check"}, headers=alice.headers
    )
    assert halt_resp.status_code == 200
    d_halted = await store.get_deployment(alice.user_id, dep_id)
    assert d_halted is not None and d_halted.status == DeploymentStatus.HALTED
    assert d_halted.requires_manual_resume is True
