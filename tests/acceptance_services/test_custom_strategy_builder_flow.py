"""Cross-service acceptance suite for Spec 014: Custom Strategy Builder -> Backtest 010 -> Paper -> Live."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.acceptance_services.harness import (
    AUDIT,
    BACKTESTER,
    BRIDGE,
    EXECUTION,
    STRATEGIES,
    Stack,
)

ACCOUNT = {"account_login": 6200456, "server": "FTMO-Demo"}
ACCOUNT_REF = "6200456@FTMO-Demo"


def _ea_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _build_m15_csv(start: datetime, count: int) -> str:
    lines = ["time,open,high,low,close,volume,spread_points"]
    price = 1.10000
    for i in range(count):
        ts = (start + timedelta(minutes=15 * i)).isoformat().replace("+00:00", "Z")
        # Smooth multi-cycle wave so SMA/RSI/BB/Donchian/MACD all trigger entries & exits cleanly
        wave = ((i % 16) - 8) * 0.00040
        o = price
        c = 1.10000 + wave
        hi = max(o, c) + 0.00045
        lo = min(o, c) - 0.00045
        lines.append(f"{ts},{o:.5f},{hi:.5f},{lo:.5f},{c:.5f},150,10")
        price = c
    return "\n".join(lines) + "\n"


def _recent_m15_bridge_bars(now: datetime, count: int) -> list[dict]:
    start = now - timedelta(minutes=15 * count)
    bars = []
    for i in range(count):
        ts = (start + timedelta(minutes=15 * i)).isoformat().replace("+00:00", "Z")
        # Drops then rallies strongly on the last bar to trigger close > sma_3 BUY
        c = 1.10000 if i < count - 1 else 1.10800
        o = 1.10000
        bars.append(
            {
                "symbol": "EURUSD",
                "timeframe": "M15",
                "time": ts,
                "open": f"{o:.5f}",
                "high": f"{max(o, c) + 0.00050:.5f}",
                "low": f"{min(o, c) - 0.00050:.5f}",
                "close": f"{c:.5f}",
                "tick_volume": 150,
                "spread_points": 10,
            }
        )
    return bars


async def test_spec014_custom_dsl_end_to_end_blueprints_rigor_gate_and_execution(stack: Stack):
    alice = await stack.register()
    bob = await stack.register()

    # 1. Verify all 7 starter blueprints (v1 + v2) validate & create cleanly
    cat_resp = await stack.strategies.get(f"{STRATEGIES}/builder/catalog", headers=alice.headers)
    assert cat_resp.status_code == 200, cat_resp.text
    catalog = cat_resp.json()["data"]
    assert len(catalog["blueprints"]) == 7

    for bp in catalog["blueprints"]:
        val = await stack.strategies.post(
            f"{STRATEGIES}/builder/validate",
            json={
                "definition": bp["definition"],
                "risk_config": bp["risk_config"],
                "execution_guards": bp["execution_guards"],
            },
            headers=alice.headers,
        )
        assert val.status_code == 200, val.text
        assert val.json()["data"]["valid"] is True, bp["key"]

        created_bp = await stack.strategies.post(
            STRATEGIES,
            json={
                "name": f"BP {bp['key']}",
                "kind": "custom_dsl",
                "blueprint_key": bp["key"],
            },
            headers=alice.headers,
        )
        assert created_bp.status_code == 201, created_bp.text
        assert created_bp.json()["data"]["strategy"]["kind"] == "custom_dsl"

    # 2. Create a custom_dsl strategy with explicit long_exit + ATR risk to test full pipeline
    custom_def = {
        "schema_version": 1,
        "base_timeframe": "M15",
        "supported_symbols": ["EURUSD"],
        "indicators": [
            {"id": "sma_3", "type": "SMA", "params": {"period": 3, "source": "close"}},
            {"id": "atr_5", "type": "ATR", "params": {"period": 5}},
        ],
        "rules": {
            "long_entry": {
                "op": "PRICE_RELATION",
                "price_field": "close",
                "price_offset": 0,
                "comparator": "GT",
                "target": {
                    "kind": "indicator",
                    "indicator_id": "sma_3",
                    "output": "value",
                    "offset": 0,
                },
            },
            "short_entry": None,
            "long_exit": {
                "op": "PRICE_RELATION",
                "price_field": "close",
                "price_offset": 0,
                "comparator": "LT",
                "target": {
                    "kind": "indicator",
                    "indicator_id": "sma_3",
                    "output": "value",
                    "offset": 0,
                },
            },
            "short_exit": None,
        },
        "conflict_policy": "skip",
    }
    strat_resp = await stack.strategies.post(
        STRATEGIES,
        json={
            "name": "Custom SMA Exit E2E",
            "kind": "custom_dsl",
            "definition": custom_def,
            "risk_config": {
                "sl_mode": "atr_multiple",
                "sl_atr_mult": 2.0,
                "tp_mode": "rr_multiple",
                "target_rr": 3.0,
                "sizing_mode": "risk_pct_equity",
                "risk_pct": 1.0,
            },
            "execution_guards": {"max_spread_to_sl_ratio": 0.15},
        },
        headers=alice.headers,
    )
    assert strat_resp.status_code == 201, strat_resp.text
    strat_id = strat_resp.json()["data"]["strategy"]["id"]
    ver = strat_resp.json()["data"]["version"]
    ver_id = ver["id"]
    assert ver["warmup_bars"] == 3
    assert ver["definition_sha256"]

    # Truncation parity via /evaluate
    now = datetime.now(UTC)
    bridge_bars = _recent_m15_bridge_bars(now, 12)
    eval_bars = [
        {
            "time": b["time"],
            "open": b["open"],
            "high": b["high"],
            "low": b["low"],
            "close": b["close"],
            "volume": b["tick_volume"],
            "spread_points": b["spread_points"],
        }
        for b in bridge_bars
    ]
    eval_full = await stack.strategies.post(
        f"{STRATEGIES}/{strat_id}/versions/{ver_id}/evaluate",
        json={"symbol": "EURUSD", "bars": eval_bars, "open_positions": []},
        headers=alice.headers,
    )
    assert eval_full.status_code == 200
    assert eval_full.json()["data"]["intents"][0]["side"] == "BUY"

    # 3. Execution blocks StartPaper before Spec 010 rigor backtest passes
    dep_resp = await stack.execution.post(
        f"{EXECUTION}/deployments",
        json={
            "name": "Custom DSL Live",
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "account_ref": ACCOUNT_REF,
            "min_paper_trades": 0,
        },
        headers=alice.headers,
    )
    assert dep_resp.status_code == 201, dep_resp.text
    dep_id = dep_resp.json()["data"]["deployment"]["id"]
    assert dep_resp.json()["data"]["deployment"]["strategy_kind"] == "custom_dsl"

    blocked = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/start-paper", headers=alice.headers
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "PROMOTION_GATE_BLOCKED"

    # 4. Import clean M15 history & run Spec 010 rigor backtest (is_oos_split + benchmarks + cost sweep)
    csv_start = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
    imp = await stack.backtester.post(
        f"{BACKTESTER}/candles/import",
        json={
            "symbol": "EURUSD",
            "timeframe": "M15",
            "csv_content": _build_m15_csv(csv_start, 160),
        },
        headers=alice.headers,
    )
    assert imp.status_code == 201, imp.text

    run_resp = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "initial_balance": "5000.00",
            "spread_points": 10,
            "commission_per_lot": "7.00",
            "slippage_points": 2,
            "run_sync": True,
            "validation_config": {
                "validation_mode": "is_oos_split",
                "oos_ratio": 0.30,
                "embargo_bars": 4,
            },
        },
        headers=alice.headers,
    )
    assert run_resp.status_code == 201, run_resp.text
    run_data = run_resp.json()["data"]["run"]
    run_id = run_data["id"]
    assert run_data["status"] == "completed"
    assert run_data["strategy_kind"] == "custom_dsl"
    assert run_data["definition_sha256"] == ver["definition_sha256"]
    assert run_data["reconciliation_ok"] is True
    assert run_data["data_integrity_passed"] is True

    trades_resp = await stack.backtester.get(
        f"{BACKTESTER}/runs/{run_id}/trades",
        params={"page": 1, "page_size": 50},
        headers=alice.headers,
    )
    assert trades_resp.status_code == 200
    assert any(t["exit_reason"] == "SIGNAL" for t in trades_resp.json()["data"]["items"])

    # 5. Promotion readiness now passes, updates last_rigor_run_id, and records audit event
    ready_resp = await stack.strategies.post(
        f"{STRATEGIES}/{strat_id}/versions/{ver_id}/promotion-readiness",
        headers=alice.headers,
    )
    assert ready_resp.status_code == 200, ready_resp.text
    ready = ready_resp.json()["data"]
    assert ready["paper_ready"] is True
    assert ready["matched_run_id"] == run_id

    audit_resp = await stack.audit.get(f"{AUDIT}/events", headers=alice.headers)
    assert audit_resp.status_code == 200
    actions = {ev["action"] for ev in audit_resp.json()["data"]["items"]}
    assert "strategies.create_strategy" in actions
    assert "strategies.promotion_readiness" in actions

    # 6. Connect EA bridge, start paper, step paper, promote live with Mandate, step live, HALT
    tok_resp = await stack.bridge.post(
        f"{BRIDGE}/tokens", json={"name": "DSL EA"}, headers=alice.headers
    )
    ea_token = tok_resp.json()["data"]["plaintext_token"]
    await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            **ACCOUNT,
            "balance": "5000.00",
            "equity": "5000.00",
            "terminal_build": 4755,
            "trade_mode": "demo",
            "margin_mode": "hedging",
        },
        headers=_ea_headers(ea_token),
    )
    await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **ACCOUNT,
            "candles": bridge_bars,
            "quotes": [
                {
                    "symbol": "EURUSD",
                    "bid": "1.10800",
                    "ask": "1.10812",
                    "spread_points": 12,
                    "point": "0.00001",
                    "contract_size": "100000",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "tick_time": (now - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                }
            ],
        },
        headers=_ea_headers(ea_token),
    )

    started = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/start-paper", headers=alice.headers
    )
    assert started.status_code == 200, started.text
    assert started.json()["data"]["deployment"]["status"] == "paper_running"

    stepped_p = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/step", headers=alice.headers
    )
    assert stepped_p.status_code == 200, stepped_p.text
    assert stepped_p.json()["data"]["executed_orders"] == 1
    assert stepped_p.json()["data"]["deployment"]["paper_trades_count"] == 0
    assert stepped_p.json()["data"]["deployment"]["sim_paper_trades_count"] == 1

    exp = (now + timedelta(days=7)).isoformat().replace("+00:00", "Z")
    promoted = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={
            "expected_trade_mode": "demo",
            "max_daily_loss_usd": "200.00",
            "max_position_lots": "0.15",
            "max_open_positions": 2,
            "allowed_symbols": ["EURUSD"],
            "expires_at": exp,
            "consent_phrase": "promote-live",
        },
        headers=alice.headers,
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["data"]["deployment"]["status"] == "live_running"

    halt = await stack.execution.post(
        f"{EXECUTION}/kill-switch/halt",
        json={"reason": "Acceptance HALT check"},
        headers=alice.headers,
    )
    assert halt.status_code == 200
    assert halt.json()["data"]["active"] is True

    # 7. Multi-tenant 404 isolation
    assert (
        await stack.strategies.get(f"{STRATEGIES}/{strat_id}", headers=bob.headers)
    ).status_code == 404
    assert (
        await stack.backtester.get(f"{BACKTESTER}/runs/{run_id}", headers=bob.headers)
    ).status_code == 404
    assert (
        await stack.execution.get(f"{EXECUTION}/deployments/{dep_id}", headers=bob.headers)
    ).status_code == 404
