"""End-to-end cross-service acceptance suite for Spec 003 (Strategy -> Backtest -> Paper -> Live -> HALT).

Runs all real services together on real MongoDB throwaway DBs with ASGI HTTP wiring:
  auth -> mt5-bridge -> strategies -> backtester -> execution -> mt5-bridge -> journal.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.acceptance_services.harness import (
    BACKTESTER,
    BRIDGE,
    EXECUTION,
    JOURNAL,
    STRATEGIES,
    Stack,
)

ACCOUNT = {"account_login": 6100123, "server": "FTMO-Demo"}
ACCOUNT_REF = "6100123@FTMO-Demo"


def _ea_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _crossover_candles(now: datetime) -> list[dict]:
    """25 closed M15 bars: early bull/bear crossovers for backtest + fresh bull crossover at -1."""
    closes: list[float] = [
        1.1050,
        1.1045,
        1.1040,
        1.1035,
        1.1030,
        1.1025,
        1.1020,
        1.1015,
        1.1010,
        1.1055,  # idx 9: crosses up EMA(3) > EMA(7) -> triggers backtest BUY
        1.1065,
        1.1070,
        1.1030,
        1.1000,  # idx 13: crosses down EMA(3) < EMA(7) -> closes BUY / opens SELL
        1.0990,
        1.0980,
        1.0970,
        1.0965,
        1.0960,
        1.0955,
        1.0952,
        1.0950,
        1.0948,
        1.0947,  # idx 23: still below slow EMA
        1.1025,  # idx 24: sharp rally crosses EMA(3) > EMA(7) on final visible bar
    ]
    start = now - timedelta(minutes=15 * len(closes))
    bars = []
    for idx, c in enumerate(closes):
        t = (start + timedelta(minutes=15 * idx)).isoformat().replace("+00:00", "Z")
        prev = closes[idx - 1] if idx > 0 else c
        o = prev
        h = max(o, c) + 0.0005
        lo = min(o, c) - 0.0005
        bars.append(
            {
                "symbol": "EURUSD",
                "timeframe": "M15",
                "time": t,
                "open": f"{o:.5f}",
                "high": f"{h:.5f}",
                "low": f"{lo:.5f}",
                "close": f"{c:.5f}",
                "tick_volume": 150 + idx,
                "spread_points": 10,
            }
        )
    return bars


async def test_spec003_end_to_end_strategy_backtest_paper_live_halt_and_isolation(stack: Stack):
    alice = await stack.register()
    bob = await stack.register()

    # 1. Alice issues an EA ingest token & sends heartbeat (demo + hedging + DST timezone)
    tok_resp = await stack.bridge.post(
        f"{BRIDGE}/tokens", json={"name": "FTMO Demo EA"}, headers=alice.headers
    )
    assert tok_resp.status_code == 201
    ea_token = tok_resp.json()["data"]["plaintext_token"]

    beat = await stack.bridge.post(
        f"{BRIDGE}/ingest/heartbeat",
        json={
            **ACCOUNT,
            "balance": "5000.00",
            "equity": "5000.00",
            "terminal_build": 4755,
            "trade_mode": "demo",
            "margin_mode": "hedging",
            "broker_timezone": "America/New_York+7",
        },
        headers=_ea_headers(ea_token),
    )
    assert beat.status_code == 200
    assert beat.json()["data"]["command_poll_interval_seconds"] == 60

    # 2. EA streams M15 bars + fresh tick quote into mt5-bridge
    now = datetime.now(UTC)
    candles = _crossover_candles(now)
    market_resp = await stack.bridge.post(
        f"{BRIDGE}/ingest/market",
        json={
            **ACCOUNT,
            "candles": candles,
            "quotes": [
                {
                    "symbol": "EURUSD",
                    "bid": "1.10250",
                    "ask": "1.10262",
                    "spread_points": 12,
                    "point": "0.00001",
                    "contract_size": "100000",
                    "volume_min": "0.01",
                    "volume_step": "0.01",
                    "volume_max": "50.00",
                    "tick_time": (now - timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
                }
            ],
        },
        headers=_ea_headers(ea_token),
    )
    assert market_resp.status_code == 200

    # 3. Alice creates & versions ema_atr_trend strategy (volume_lots=0.30, later clamped by Mandate to 0.15)
    strat_resp = await stack.strategies.post(
        f"{STRATEGIES}",
        json={
            "name": "EURUSD Crossover E2E",
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 3, "slow_period": 7, "atr_period": 5, "volume_lots": 0.30},
            "description": "E2E spec 003 strategy",
        },
        headers=alice.headers,
    )
    assert strat_resp.status_code == 201, strat_resp.text
    strat_id = strat_resp.json()["data"]["strategy"]["id"]
    ver_id = strat_resp.json()["data"]["version"]["id"]

    # 4. Alice runs causal backtest fetching candles directly from mt5-bridge
    bt_resp = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "initial_balance": "5000.00",
            "spread_points": 10,
            "commission_per_lot": "7.00",
            "slippage_points": 1,
            "run_sync": True,
        },
        headers=alice.headers,
    )
    assert bt_resp.status_code == 201, bt_resp.text
    bt_run = bt_resp.json()["data"]["run"]
    assert bt_run["status"] == "completed"
    assert bt_run["reconciliation_ok"] is True
    assert bt_run["metrics"]["total_trades"] >= 1

    # 5. Alice creates execution deployment (min_paper_trades=1)
    dep_resp = await stack.execution.post(
        f"{EXECUTION}/deployments",
        json={
            "name": "EURUSD Bot E2E",
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "account_ref": ACCOUNT_REF,
            "min_paper_trades": 1,
        },
        headers=alice.headers,
    )
    assert dep_resp.status_code == 201
    dep_id = dep_resp.json()["data"]["deployment"]["id"]

    # Promotion gate rejects premature live promotion before min_paper_trades
    exp_iso = (now + timedelta(days=7)).isoformat().replace("+00:00", "Z")
    premature = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={
            "expected_trade_mode": "demo",
            "max_daily_loss_usd": "200.00",
            "max_position_lots": "0.15",
            "max_open_positions": 2,
            "allowed_symbols": ["EURUSD"],
            "expires_at": exp_iso,
            "consent_phrase": "promote-live",
        },
        headers=alice.headers,
    )
    assert premature.status_code == 409
    assert premature.json()["error"]["code"] == "PROMOTION_GATE_REJECTED"

    # 6. Start paper & step on live bridge market feed -> executes paper entry, meets promotion gate
    assert (
        await stack.execution.post(
            f"{EXECUTION}/deployments/{dep_id}/start-paper", headers=alice.headers
        )
    ).status_code == 200
    paper_step = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/step", headers=alice.headers
    )
    assert paper_step.status_code == 200, paper_step.text
    assert paper_step.json()["data"]["deployment"]["paper_trades_count"] == 0
    assert paper_step.json()["data"]["deployment"]["sim_paper_trades_count"] == 1

    # D1: sim_paper never satisfies min_paper_trades; create a min_paper_trades=0 deployment for live checks
    still_blocked = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={
            "expected_trade_mode": "demo",
            "max_daily_loss_usd": "200.00",
            "max_position_lots": "0.15",
            "max_open_positions": 2,
            "allowed_symbols": ["EURUSD"],
            "expires_at": exp_iso,
            "consent_phrase": "promote-live",
        },
        headers=alice.headers,
    )
    assert still_blocked.status_code == 409
    assert still_blocked.json()["error"]["code"] == "PROMOTION_GATE_REJECTED"

    dep_live_resp = await stack.execution.post(
        f"{EXECUTION}/deployments",
        json={
            "name": "EURUSD Live Direct",
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "account_ref": ACCOUNT_REF,
            "min_paper_trades": 0,
        },
        headers=alice.headers,
    )
    assert dep_live_resp.status_code == 201
    dep_id = dep_live_resp.json()["data"]["deployment"]["id"]

    # 7. Promote to live (demo Mandate clamps lots 0.30 -> 0.15) & enforce trade_mode match
    real_mismatch = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={
            "expected_trade_mode": "real",
            "max_daily_loss_usd": "200.00",
            "max_position_lots": "0.15",
            "max_open_positions": 2,
            "allowed_symbols": ["EURUSD"],
            "expires_at": exp_iso,
            "consent_phrase": "promote-live",
        },
        headers=alice.headers,
    )
    assert real_mismatch.status_code == 400
    assert real_mismatch.json()["error"]["code"] == "RISK_DISCLAIMER_REQUIRED"

    promoted = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/promote-live",
        json={
            "expected_trade_mode": "demo",
            "max_daily_loss_usd": "200.00",
            "max_position_lots": "0.15",
            "max_open_positions": 2,
            "allowed_symbols": ["EURUSD"],
            "expires_at": exp_iso,
            "consent_phrase": "promote-live",
        },
        headers=alice.headers,
    )
    assert promoted.status_code == 200

    # 8. Live step enqueues clamped OPEN_MARKET (0.15 lots) into mt5-bridge -> EA polls, acks, syncs deals
    live_step = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/step", headers=alice.headers
    )
    assert live_step.status_code == 200, live_step.text
    step_data = live_step.json()["data"]
    assert step_data["executed_orders"] == 1
    assert step_data["clamps"][0]["clamped"] == "0.15"

    ea_next = await stack.bridge.get(
        f"{BRIDGE}/commands/next",
        params=ACCOUNT,
        headers=_ea_headers(ea_token),
    )
    assert ea_next.status_code == 200
    assert ea_next.json()["data"]["poll_interval_seconds"] == 2
    cmd = ea_next.json()["data"]["command"]
    assert cmd["action"] == "OPEN_MARKET"
    assert cmd["volume_lots"] == 0.15

    ack = await stack.bridge.post(
        f"{BRIDGE}/commands/{cmd['id']}/ack",
        json={
            "outcome": "done",
            "retcode": 10009,
            "message": "TRADE_RETCODE_DONE",
            "deal_ticket": 88001,
            "position_ticket": 77001,
            "fill_price": "1.10262",
        },
        headers=_ea_headers(ea_token),
    )
    assert ack.status_code == 200

    pos_sync = await stack.bridge.post(
        f"{BRIDGE}/ingest/positions",
        json={
            **ACCOUNT,
            "positions": [
                {
                    "ticket": 77001,
                    "symbol": "EURUSD",
                    "side": "BUY",
                    "volume_lots": "0.15",
                    "open_price": "1.10262",
                    "sl": "1.09800",
                    "tp": "1.11200",
                    "profit": "0.00",
                    "magic": 3001,
                    "comment": f"TB:{cmd['command_id'][:20]}",
                    "opened_at": now.isoformat().replace("+00:00", "Z"),
                }
            ],
        },
        headers=_ea_headers(ea_token),
    )
    assert pos_sync.status_code == 200

    # Reconcile confirms pending command promoted to ticket 77001 & matches EA open positions
    reconcile_ok = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/reconcile", headers=alice.headers
    )
    assert reconcile_ok.status_code == 200
    assert reconcile_ok.json()["data"]["ok"] is True
    assert (
        reconcile_ok.json()["data"]["deployment"]["open_positions"][0]["position_ticket"] == 77001
    )

    # 9. Global HALT flattens ticket 77001 via CLOSE_POSITION(position_ticket=77001) & EA picks it up
    halt = await stack.execution.post(
        f"{EXECUTION}/kill-switch/halt",
        json={"reason": "E2E global stop"},
        headers=alice.headers,
    )
    assert halt.status_code == 200
    assert halt.json()["data"]["active"] is True

    halt_cmd = await stack.bridge.get(
        f"{BRIDGE}/commands/next", params=ACCOUNT, headers=_ea_headers(ea_token)
    )
    close_cmd = halt_cmd.json()["data"]["command"]
    assert close_cmd is not None
    assert close_cmd["action"] == "CLOSE_POSITION"
    assert close_cmd["position_ticket"] == 77001

    # EA pushes closed entry/exit deals to bridge -> recorded in journal!
    t_exit = (now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
    deals_push = await stack.bridge.post(
        f"{BRIDGE}/ingest/deals",
        json={
            **ACCOUNT,
            "deals": [
                {
                    "ticket": 88001,
                    "position_id": 77001,
                    "time": now.isoformat().replace("+00:00", "Z"),
                    "type": 0,
                    "entry": 0,
                    "symbol": "EURUSD",
                    "volume": "0.15",
                    "price": "1.10262",
                    "commission": "-0.52",
                    "swap": "0",
                    "fee": "0",
                    "profit": "0",
                },
                {
                    "ticket": 88002,
                    "position_id": 77001,
                    "time": t_exit,
                    "type": 1,
                    "entry": 1,
                    "symbol": "EURUSD",
                    "volume": "0.15",
                    "price": "1.10302",
                    "commission": "-0.53",
                    "swap": "0",
                    "fee": "0",
                    "profit": "6.00",
                },
            ],
        },
        headers=_ea_headers(ea_token),
    )
    assert deals_push.status_code == 200
    assert deals_push.json()["data"]["trades_upserted"] == 1
    trades = await stack.journal.get(f"{JOURNAL}/trades", headers=alice.headers)
    assert len(trades.json()["data"]["items"]) == 1

    # 10. Simulate BookMismatch detection on missing broker position -> marks has_unresolved_mismatch
    reconcile_mismatch = await stack.bridge.post(
        f"{BRIDGE}/ingest/positions",
        json={**ACCOUNT, "positions": []},
        headers=_ea_headers(ea_token),
    )
    assert reconcile_mismatch.status_code == 200
    rec_bad = await stack.execution.post(
        f"{EXECUTION}/deployments/{dep_id}/reconcile", headers=alice.headers
    )
    assert rec_bad.status_code == 200
    assert rec_bad.json()["data"]["ok"] is False
    assert rec_bad.json()["data"]["deployment"]["has_unresolved_mismatch"] is True

    # Audit ledger SHA-256 chain stays valid across full lifecycle
    events = await stack.execution.get(
        f"{EXECUTION}/deployments/{dep_id}/events", headers=alice.headers
    )
    assert events.status_code == 200
    assert events.json()["data"]["chain_valid"] is True

    # 11. Multi-tenant isolation: Bob sees zero of Alice's strategies, backtests, deployments, or trades
    assert (
        await stack.strategies.get(f"{STRATEGIES}/{strat_id}", headers=bob.headers)
    ).status_code == 404
    assert (
        await stack.backtester.get(f"{BACKTESTER}/runs/{bt_run['id']}", headers=bob.headers)
    ).status_code == 404
    assert (
        await stack.execution.get(f"{EXECUTION}/deployments/{dep_id}", headers=bob.headers)
    ).status_code == 404
    assert (await stack.execution.get(f"{EXECUTION}/deployments", headers=bob.headers)).json()[
        "data"
    ]["items"] == []
    assert (await stack.journal.get(f"{JOURNAL}/trades", headers=bob.headers)).json()["data"][
        "items"
    ] == []


async def test_spec010_params_override_and_favorites_cross_service(stack: Stack):
    alice = await stack.register()
    now = datetime.now(UTC)
    candles = _crossover_candles(now)

    # Seed candles via backtester CSV import
    csv_lines = ["time,open,high,low,close,volume,spread_points"] + [
        f"{c['time']},{c['open']},{c['high']},{c['low']},{c['close']},{c['tick_volume']},{c['spread_points']}"
        for c in candles
    ]
    imp = await stack.backtester.post(
        f"{BACKTESTER}/candles/import",
        json={"symbol": "EURUSD", "timeframe": "M15", "csv_content": "\n".join(csv_lines)},
        headers=alice.headers,
    )
    assert imp.status_code == 201

    strat = await stack.strategies.post(
        f"{STRATEGIES}",
        json={
            "name": "Spec010 Override E2E",
            "template_key": "ema_atr_trend",
            "params": {"fast_period": 5, "slow_period": 15, "atr_period": 5},
            "risk_config": {"sl_mode": "pips", "sl_pips": 20.0, "target_rr": 2.0},
            "execution_guards": {"max_spread_pips": 2.5},
        },
        headers=alice.headers,
    )
    assert strat.status_code == 201
    strat_id = strat.json()["data"]["strategy"]["id"]
    ver_id = strat.json()["data"]["version"]["id"]
    assert strat.json()["data"]["version"]["risk_config"]["sl_pips"] == 20.0

    # Valid params_override runs end-to-end through StrategiesHttpGateway -> /internal/signals
    bt_ok = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "initial_balance": "5000.00",
            "run_sync": True,
            "params_override": {"fast_period": 3, "slow_period": 7},
        },
        headers=alice.headers,
    )
    assert bt_ok.status_code == 201, bt_ok.text
    run_ok = bt_ok.json()["data"]["run"]
    assert run_ok["status"] == "completed"
    assert run_ok["params"]["fast_period"] == 3
    assert run_ok["params"]["slow_period"] == 7
    assert "payoff_ratio" in run_ok["metrics"]

    # Invalid params_override is rejected strictly by strategies_service and fails the run cleanly
    bt_bad = await stack.backtester.post(
        f"{BACKTESTER}/runs",
        json={
            "strategy_id": strat_id,
            "strategy_version_id": ver_id,
            "symbol": "EURUSD",
            "timeframe": "M15",
            "initial_balance": "5000.00",
            "run_sync": True,
            "params_override": {"fast_period": 50, "slow_period": 10},
        },
        headers=alice.headers,
    )
    assert bt_bad.status_code == 201
    assert bt_bad.json()["data"]["run"]["status"] == "failed"
    assert "slow_period" in bt_bad.json()["data"]["run"]["error_message"]

    # Favorite toggle + filter
    fav = await stack.backtester.patch(
        f"{BACKTESTER}/runs/{run_ok['id']}/favorite",
        json={"is_favorite": True},
        headers=alice.headers,
    )
    assert fav.status_code == 200
    assert fav.json()["data"]["run"]["is_favorite"] is True

    fav_list = await stack.backtester.get(
        f"{BACKTESTER}/runs",
        params={"favorites_only": "true"},
        headers=alice.headers,
    )
    assert fav_list.status_code == 200
    assert [r["id"] for r in fav_list.json()["data"]["items"]] == [run_ok["id"]]
