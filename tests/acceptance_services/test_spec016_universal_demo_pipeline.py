"""Cross-service acceptance matrix for Spec 016: universal template + custom_dsl demo pipeline."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt

from .harness import (
    AUDIT,
    BACKTESTER,
    BRIDGE,
    EXECUTION,
    SECRET,
    STRATEGIES,
    Stack,
)

ACCOUNT = {"account_login": 5039281, "server": "MetaQuotes-Demo"}
ACCOUNT_REF = "5039281@MetaQuotes-Demo"


def _ea_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _build_ohlcv_csv(
    start: datetime, count: int, *, step_minutes: int, base: float, step_px: float, spike_tail: bool
) -> str:
    rows = ["time,open,high,low,close,volume,spread_points"]
    price = base
    for i in range(count):
        t = start + timedelta(minutes=step_minutes * i)
        if spike_tail and i >= count - 4:
            # Sharp dip then rally triggers crossover/RSI/ATR entries reliably.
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


async def test_spec016_universal_template_and_custom_dsl_demo_pipeline(stack: Stack):
    alice = await stack.register()
    bob = await stack.register()
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    # 1. Connect EA v2.1 heartbeat + EURUSD (M15) + GOLD (XAUUSD alias, H1) market telemetry
    tok_resp = await stack.bridge.post(
        f"{BRIDGE}/tokens", json={"name": "Spec016 EA"}, headers=alice.headers
    )
    assert tok_resp.status_code == 201
    ea_token = tok_resp.json()["data"]["plaintext_token"]

    hb = await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            **ACCOUNT,
            "balance": "5000.00",
            "equity": "5000.00",
            "terminal_build": 4755,
            "trade_mode": "demo",
            "margin_mode": "hedging",
            "order_execution_enabled": True,
            "allow_real_execution": False,
        },
        headers=_ea_headers(ea_token),
    )
    assert hb.status_code == 200

    # Push initial quotes ONLY (no warmup bars yet so preflight checks missing bars -> sync-candles)
    eur_bars_csv = _build_ohlcv_csv(
        now - timedelta(minutes=15 * 60),
        60,
        step_minutes=15,
        base=1.10000,
        step_px=0.00040,
        spike_tail=True,
    )
    gold_bars_csv = _build_ohlcv_csv(
        now - timedelta(hours=60),
        60,
        step_minutes=60,
        base=2650.00,
        step_px=2.50,
        spike_tail=True,
    )

    mkt_init = await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **ACCOUNT,
            "candles": [],
            "quotes": [
                {
                    "symbol": "EURUSD",
                    "bid": "1.10500",
                    "ask": "1.10510",
                    "spread_points": 10,
                    "point": "0.00001",
                    "contract_size": "100000",
                    "tick_size": "0.00001",
                    "tick_value": "1.00",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "stops_level": 5,
                    "freeze_level": 0,
                    "market_open": True,
                    "tick_time": (now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                },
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
                    "tick_time": (now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                },
            ],
        },
        headers=_ea_headers(ea_token),
    )
    assert mkt_init.status_code == 200

    # Discovery symbols endpoint returns live broker specs
    syms_resp = await stack.bridge.get(
        f"{BRIDGE}/accounts/{ACCOUNT_REF}/symbols", headers=alice.headers
    )
    assert syms_resp.status_code == 200
    assert {s["symbol"] for s in syms_resp.json()["data"]["items"]} == {"EURUSD", "GOLD"}

    # 2. PATH A (Template): ema_atr_trend, fixed_lots=0.15, EURUSD, M15, no BE/trail
    imp_eur = await stack.backtester.post(
        f"{BACKTESTER}/candles/import",
        json={"symbol": "EURUSD", "timeframe": "M15", "csv_content": eur_bars_csv},
        headers=alice.headers,
    )
    assert imp_eur.status_code == 201

    tpl_strat = await stack.strategies.post(
        f"{STRATEGIES}",
        json={
            "name": "Template EMA M15",
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 3, "slow_period": 8, "atr_period": 5},
        },
        headers=alice.headers,
    )
    assert tpl_strat.status_code == 201, tpl_strat.text
    tpl_id = tpl_strat.json()["data"]["strategy"]["id"]
    tpl_ver_id = tpl_strat.json()["data"]["version"]["id"]

    # Run with unsaved params_override -> from-backtest MUST reject with 409 VERSION_SAVE_REQUIRED
    drift_bt = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": tpl_id,
            "strategy_version_id": tpl_ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "initial_balance": "5000.00",
            "params_override": {"fast_period": 4, "slow_period": 10, "atr_period": 5},
            "run_sync": True,
        },
        headers=alice.headers,
    )
    assert drift_bt.status_code == 201
    drift_run_id = drift_bt.json()["data"]["run"]["id"]
    blocked_ov = await stack.execution.post(
        f"{EXECUTION}/deployments/from-backtest/{drift_run_id}",
        json={"account_ref": ACCOUNT_REF},
        headers=alice.headers,
    )
    assert blocked_ov.status_code == 409
    assert blocked_ov.json()["error"]["code"] == "VERSION_SAVE_REQUIRED"

    # Rigor Spec 010 backtest matching pinned template version
    tpl_bt = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": tpl_id,
            "strategy_version_id": tpl_ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "initial_balance": "5000.00",
            "risk_config": {
                "sl_mode": "atr_multiple",
                "sl_atr_mult": 1.5,
                "tp_mode": "rr_multiple",
                "target_rr": 2.0,
                "sizing_mode": "fixed_lots",
                "fixed_lots": 0.15,
            },
            "execution_guards": {"max_spread_to_sl_ratio": 0.20},
            "validation_config": {
                "validation_mode": "is_oos_split",
                "oos_ratio": 0.30,
                "benchmark_config": {"include_buy_and_hold": True, "random_trials": 50},
            },
            "run_sync": True,
        },
        headers=alice.headers,
    )
    assert tpl_bt.status_code == 201, tpl_bt.text
    tpl_run_id = tpl_bt.json()["data"]["run"]["id"]

    dep_a_resp = await stack.execution.post(
        f"{EXECUTION}/deployments/from-backtest/{tpl_run_id}",
        json={"account_ref": ACCOUNT_REF, "name": "Template Demo M15"},
        headers=alice.headers,
    )
    assert dep_a_resp.status_code == 201, dep_a_resp.text
    dep_a_id = dep_a_resp.json()["data"]["deployment"]["id"]

    # Preflight fails warmup_bars_ready until candles synced
    pf_missing = await stack.execution.get(
        f"{EXECUTION}/deployments/{dep_a_id}/preflight", headers=alice.headers
    )
    assert pf_missing.status_code == 200
    assert pf_missing.json()["data"]["ready"] is False
    assert pf_missing.json()["data"]["checks"]["warmup_bars_ready"]["passed"] is False

    sync_resp = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_a_id}/preflight/sync-candles", headers=alice.headers
    )
    assert sync_resp.status_code == 202
    assert len(sync_resp.json()["data"]["jobs"]) == 1

    # EA polls & acks the read-only FETCH_CANDLES job, then uploads EURUSD M15 bars
    fetch_cmd = (
        await stack.bridge.get(
            f"{BRIDGE}/commands/next", params=ACCOUNT, headers=_ea_headers(ea_token)
        )
    ).json()["data"]["command"]
    assert fetch_cmd is not None and fetch_cmd["action"] == "FETCH_CANDLES"
    assert (
        await stack.bridge.post(
            f"{BRIDGE}/commands/{fetch_cmd['id']}/ack",
            json={"outcome": "done", "retcode": 0, "message": "Uploaded 60 candles"},
            headers=_ea_headers(ea_token),
        )
    ).status_code == 200

    await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **ACCOUNT,
            "candles": _bars_from_csv(eur_bars_csv, "EURUSD", "M15"),
            "quotes": [],
        },
        headers=_ea_headers(ea_token),
    )
    pf_ok = await stack.execution.get(
        f"{EXECUTION}/deployments/{dep_a_id}/preflight", headers=alice.headers
    )
    assert pf_ok.status_code == 200
    assert pf_ok.json()["data"]["ready"] is True

    start_a = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_a_id}/start-broker-demo",
        json={
            "max_daily_loss_usd": "300.00",
            "max_position_lots": "1.00",
            "max_open_positions": 4,
            "max_consecutive_losses": 5,
        },
        headers=alice.headers,
    )
    assert start_a.status_code == 200, start_a.text
    assert start_a.json()["data"]["deployment"]["status"] == "demo_running"

    # 3. PATH B (Custom DSL Builder): risk_pct_equity=1.0, BE=1.5R, ATR trail, XAUUSD -> GOLD, H1
    imp_gold = await stack.backtester.post(
        f"{BACKTESTER}/candles/import",
        json={"symbol": "XAUUSD", "timeframe": "H1", "csv_content": gold_bars_csv},
        headers=alice.headers,
    )
    assert imp_gold.status_code == 201

    dsl_def = {
        "schema_version": 1,
        "base_timeframe": "H1",
        "supported_symbols": ["XAUUSD"],
        "indicators": [
            {"id": "ema_fast", "type": "EMA", "params": {"period": 3, "source": "close"}},
            {"id": "ema_slow", "type": "EMA", "params": {"period": 8, "source": "close"}},
            {"id": "atr_14", "type": "ATR", "params": {"period": 5}},
        ],
        "rules": {
            "long_entry": {
                "op": "GT",
                "left": {"kind": "indicator", "indicator_id": "ema_fast", "output": "value"},
                "right": {"kind": "indicator", "indicator_id": "ema_slow", "output": "value"},
            },
            "short_entry": {
                "op": "LT",
                "left": {"kind": "indicator", "indicator_id": "ema_fast", "output": "value"},
                "right": {"kind": "indicator", "indicator_id": "ema_slow", "output": "value"},
            },
            "long_exit": None,
            "short_exit": None,
        },
        "conflict_policy": "skip",
    }
    dsl_strat = await stack.strategies.post(
        f"{STRATEGIES}",
        json={
            "name": "Custom DSL XAUUSD H1",
            "kind": "custom_dsl",
            "definition": dsl_def,
        },
        headers=alice.headers,
    )
    assert dsl_strat.status_code == 201, dsl_strat.text
    dsl_id = dsl_strat.json()["data"]["strategy"]["id"]
    dsl_ver_id = dsl_strat.json()["data"]["version"]["id"]

    dsl_bt = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": dsl_id,
            "strategy_version_id": dsl_ver_id,
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "initial_balance": "5000.00",
            "risk_config": {
                "sl_mode": "atr_multiple",
                "sl_atr_mult": 1.5,
                "tp_mode": "rr_multiple",
                "target_rr": 3.0,
                "sizing_mode": "risk_pct_equity",
                "risk_pct": 1.0,
                "be_trigger_r": 1.5,
                "be_offset_pips": 1.0,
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
    assert dsl_bt.status_code == 201, dsl_bt.text
    dsl_run_id = dsl_bt.json()["data"]["run"]["id"]

    dep_b_resp = await stack.execution.post(
        f"{EXECUTION}/deployments/from-backtest/{dsl_run_id}",
        json={"account_ref": ACCOUNT_REF, "broker_symbol": "GOLD"},
        headers=alice.headers,
    )
    assert dep_b_resp.status_code == 201, dep_b_resp.text
    dep_b = dep_b_resp.json()["data"]["deployment"]
    dep_b_id = dep_b["id"]
    assert dep_b["canonical_symbol"] == "XAUUSD"
    assert dep_b["broker_symbol"] == "GOLD"
    assert dep_b["magic_number"] != dep_a_resp.json()["data"]["deployment"]["magic_number"]

    # EA uploads GOLD H1 bars -> preflight passes -> start-broker-demo
    await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **ACCOUNT,
            "candles": _bars_from_csv(gold_bars_csv, "GOLD", "H1"),
            "quotes": [],
        },
        headers=_ea_headers(ea_token),
    )
    start_b = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_b_id}/start-broker-demo",
        json={
            "max_daily_loss_usd": "300.00",
            "max_position_lots": "2.00",
            "max_open_positions": 4,
            "max_consecutive_losses": 5,
        },
        headers=alice.headers,
    )
    assert start_b.status_code == 200, start_b.text

    # 4. Run ExecutionRunnerLoop once -> evaluates both bots, queues GOLD entry (and EURUSD if signal)
    runner = stack.execution_app.state.container.runner_loop  # type: ignore[attr-defined]
    stepped = await runner.run_once()
    assert stepped >= 1

    cmds_resp = await stack.bridge.get(
        f"{BRIDGE}/commands",
        params={"account_ref": ACCOUNT_REF, "deployment_id": dep_b_id},
        headers=alice.headers,
    )
    assert cmds_resp.status_code == 200
    gold_cmds = cmds_resp.json()["data"]["items"]
    assert len(gold_cmds) == 1
    assert gold_cmds[0]["action"] == "OPEN_MARKET"
    assert gold_cmds[0]["symbol"] == "GOLD"
    assert gold_cmds[0]["magic"] == dep_b["magic_number"]

    # Second runner tick on SAME closed bar MUST NOT duplicate the order
    await runner.run_once()
    cmds_after = (
        await stack.bridge.get(
            f"{BRIDGE}/commands",
            params={"account_ref": ACCOUNT_REF, "deployment_id": dep_b_id},
            headers=alice.headers,
        )
    ).json()["data"]["items"]
    assert len(cmds_after) == 1

    # EA leases & acks GOLD command, reports open position, and price jumps +2.5R -> BE MODIFY_SL_TP
    ea_cmd = (
        await stack.bridge.get(
            f"{BRIDGE}/commands/next", params=ACCOUNT, headers=_ea_headers(ea_token)
        )
    ).json()["data"]["command"]
    # Drain until we ack all OPEN_MARKET commands
    seen_cmds = []
    while ea_cmd is not None:
        if ea_cmd["action"] == "OPEN_MARKET":
            seen_cmds.append(ea_cmd)
            pos_ticket = 77050 + len(seen_cmds)
        else:
            pos_ticket = None
        ack = await stack.bridge.post(
            f"{BRIDGE}/commands/{ea_cmd['id']}/ack",
            json={
                "outcome": "done",
                "retcode": 10009,
                "message": "TRADE_RETCODE_DONE",
                "deal_ticket": 88050 + len(seen_cmds),
                "position_ticket": pos_ticket,
                "fill_price": "2665.25" if ea_cmd["symbol"] == "GOLD" else "1.10510",
            },
            headers=_ea_headers(ea_token),
        )
        assert ack.status_code == 200
        ea_cmd = (
            await stack.bridge.get(
                f"{BRIDGE}/commands/next", params=ACCOUNT, headers=_ea_headers(ea_token)
            )
        ).json()["data"]["command"]

    gold_ticket = 77050 + next(
        i + 1 for i, c in enumerate(seen_cmds) if c["deployment_id"] == dep_b_id
    )
    open_positions_payload = [
        {
            "ticket": 77050 + i + 1,
            "symbol": c["symbol"],
            "side": c["side"],
            "volume_lots": str(c["volume_lots"]),
            "open_price": "2665.25" if c["symbol"] == "GOLD" else "1.10510",
            "sl": str(c["sl"]) if c["sl"] is not None else None,
            "tp": str(c["tp"]) if c["tp"] is not None else None,
            "profit": "0.00",
            "magic": c["magic"],
            "comment": f"TB:{c['command_id'][:20]}",
            "opened_at": now.isoformat().replace("+00:00", "Z"),
        }
        for i, c in enumerate(seen_cmds)
    ]
    pos_ing = await stack.bridge.post(
        f"{BRIDGE}/ingest/positions",
        json={**ACCOUNT, "positions": open_positions_payload},
        headers=_ea_headers(ea_token),
    )
    assert pos_ing.status_code == 200, pos_ing.text

    # Reconcile via runner + push favorable GOLD quote (+40.00 move >> 1.5R) -> BE/trail MODIFY_SL_TP
    gold_cmd = next(c for c in seen_cmds if c["deployment_id"] == dep_b_id)
    fav_bid = "2710.00" if gold_cmd["side"] == "BUY" else "2620.00"
    fav_ask = "2710.25" if gold_cmd["side"] == "BUY" else "2620.25"
    await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **ACCOUNT,
            "candles": [],
            "quotes": [
                {
                    "symbol": "GOLD",
                    "bid": fav_bid,
                    "ask": fav_ask,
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
                },
                {
                    "symbol": "EURUSD",
                    "bid": "1.10500",
                    "ask": "1.10510",
                    "spread_points": 10,
                    "point": "0.00001",
                    "contract_size": "100000",
                    "tick_size": "0.00001",
                    "tick_value": "1.00",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "stops_level": 5,
                    "freeze_level": 0,
                    "market_open": True,
                    "tick_time": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                },
            ],
        },
        headers=_ea_headers(ea_token),
    )
    await runner.run_once()

    mod_cmds = (
        await stack.bridge.get(
            f"{BRIDGE}/commands",
            params={"account_ref": ACCOUNT_REF, "deployment_id": dep_b_id},
            headers=alice.headers,
        )
    ).json()["data"]["items"]
    assert any(
        c["action"] == "MODIFY_SL_TP" and c["position_ticket"] == gold_ticket for c in mod_cmds
    )

    # Parity report & magic-scoped Flatten
    parity = await stack.execution.get(
        f"{EXECUTION}/deployments/{dep_b_id}/parity", headers=alice.headers
    )
    assert parity.status_code == 200
    assert parity.json()["data"]["baseline_backtest_run_id"] == dsl_run_id

    flat = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_b_id}/flatten", headers=alice.headers
    )
    assert flat.status_code == 200
    assert flat.json()["data"]["deployment"]["status"] == "paused"

    # 5. Real-account 409 denial + audit, discovery_sandbox 403, and cross-tenant 404
    await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            "account_login": 999888,
            "server": "RealBroker-Live",
            "balance": "5000.00",
            "equity": "5000.00",
            "trade_mode": "real",
            "margin_mode": "hedging",
            "order_execution_enabled": False,
            "allow_real_execution": False,
        },
        headers=_ea_headers(ea_token),
    )
    real_dep = (
        await stack.execution.post(
            f"{EXECUTION}/deployments",
            json={
                "name": "Blocked Real Bot",
                "strategy_id": tpl_id,
                "strategy_version_id": tpl_ver_id,
                "symbol": "EURUSD",
                "timeframe": "M15",
                "account_ref": "999888@RealBroker-Live",
                "mode_target": "broker_demo",
            },
            headers=alice.headers,
        )
    ).json()["data"]["deployment"]
    real_deny = await stack.execution.post(
        f"{EXECUTION}/deployments/{real_dep['id']}/start-broker-demo",
        json={
            "max_daily_loss_usd": "100.00",
            "max_position_lots": "0.10",
            "max_open_positions": 1,
            "max_consecutive_losses": 3,
        },
        headers=alice.headers,
    )
    assert real_deny.status_code == 409
    assert real_deny.json()["error"]["code"] == "ACCOUNT_MODE_MISMATCH"

    audit_actions = {
        ev["action"]
        for ev in (await stack.audit.get(f"{AUDIT}/events", headers=alice.headers)).json()["data"][
            "items"
        ]
    }
    assert "execution.demo_started" in audit_actions
    assert "execution.demo_order_queued" in audit_actions
    assert "execution.demo_sl_modified" in audit_actions
    assert "execution.demo_flattened" in audit_actions
    assert "execution.demo_mode_violation" in audit_actions

    tok_now = datetime.now(UTC)
    sandbox_token = jwt.encode(
        {
            "sub": alice.user_id,
            "email": alice.email,
            "role": alice.role,
            "account_kind": "discovery_sandbox",
            "iat": tok_now,
            "exp": tok_now + timedelta(minutes=15),
        },
        SECRET,
        algorithm="HS256",
    )
    sb_resp = await stack.execution.get(
        f"{EXECUTION}/deployments", headers={"Authorization": f"Bearer {sandbox_token}"}
    )
    assert sb_resp.status_code == 403
    assert sb_resp.json()["error"]["code"] == "SANDBOX_EXECUTION_FORBIDDEN"

    # Cross-tenant 404 isolation
    assert (
        await stack.execution.get(f"{EXECUTION}/deployments/{dep_b_id}", headers=bob.headers)
    ).status_code == 404
    assert (
        await stack.execution.get(
            f"{EXECUTION}/deployments/{dep_b_id}/preflight", headers=bob.headers
        )
    ).status_code == 404
    assert (
        await stack.execution.get(f"{EXECUTION}/deployments/{dep_b_id}/parity", headers=bob.headers)
    ).status_code == 404
    assert (
        await stack.bridge.get(f"{BRIDGE}/accounts/{ACCOUNT_REF}/symbols", headers=bob.headers)
    ).status_code == 404
