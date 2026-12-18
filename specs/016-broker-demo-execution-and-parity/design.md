# 016 — Universal Strategy-to-Broker-Demo Execution Pipeline, Risk Parity & Drift Monitor (design)

- **Status:** in-progress
- **Date:** 2026-12-18
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/016-broker-demo-execution-ui/design.md`
- **Services touched:** `execution` (`8008`), `mt5-bridge` (`8005` + `ea/TradingJournalBridge.mq5` v2.1), `strategies` (`8006`), `backtester` (`8007`), `audit` (`8010`)
- **Depends on:** [002](../002-mt5-ea-bridge-sync/design.md) (`mt5-bridge` EA), [003](../003-strategy-backtest-live/design.md) (`execution`, `Mandate`, `HALT`), [009](../009-observability-and-audit-trail/design.md) (`audit_events`, `X-Request-ID`), [010](../010-backtest-rigor-and-trade-inspector/design.md) (`RiskConfig`, `ExecutionGuards`, BE/ATR/R trailing, `SymbolSpec`), [011](../011-contextual-help-and-tutorials/design.md) (help topics), [014](../014-strategy-builder/design.md) (`custom_dsl`, 14 causal indicators, 7 blueprints, `promotion-readiness`) · optionally [015](../015-guided-strategy-discovery-agent/design.md)

## 1. Intent

The platform already lets traders create **any** strategy in the simulator or Custom Strategy Builder (`kind: "template"` or `kind: "custom_dsl"`, built from scratch with any of the 14 causal indicators, cloned from any of the 7 blueprints, imported via JSON, or tuned via `v2+` versions) and validate it with Spec `010` rigor. However, auditing `services/execution` and `services/mt5-bridge/ea/TradingJournalBridge.mq5` reveals that the end-to-end deployment pipeline breaks between **Backtest** and **Real Broker-Demo Execution**:

1. `PaperBrokerGateway` is an isolated in-memory mock (`fill_price=1.10000`) that never connects to `mt5-bridge` or an MT5 Demo account.
2. `StepDeployment` only advances on manual `POST /api/v1/execution/deployments/{id}/step` calls — there is no autonomous closed-bar runner.
3. `strategies` `/internal/evaluate` emits fixed `volume_lots = 0.10` and static SL/TP; `execution` does not inherit or enforce the backtest's `RiskConfig` (`fixed_lots | risk_pct_equity | risk_usd_fixed`), `sl_mode`/`tp_mode`, `ExecutionGuards` (`session`, `max_spread_pips`, `max_spread_to_sl_ratio`), Break-Even, or trailing stops (`atr | r_multiple`).
4. `Deployment` has no canonical-to-broker symbol aliasing (e.g., `XAUUSD` → `GOLD`, `NAS100` → `US100Cash`), `TradingJournalBridge.mq5` streams only a single `StreamTimeframe`, `max_stale_seconds=300` breaks `H1`/`H4`/`D1` deployments and weekends, `promotion-readiness` is only enforced on `custom_dsl` (not `template`), warmup candles are not auto-fetched per strategy `warmup_bars`, reconciliation is manual, and there is no backtest-vs-demo drift monitor.

This spec completes the **100% strategy-agnostic end-to-end deployment pipeline** so **any strategy created in the simulator or builder** flows seamlessly from **Creation → Rigor Backtest → Immutable Version & Readiness → Autonomous MT5 Broker-Demo Execution → Live Drift Verification → Optional Live Promotion**, with zero strategy-specific logic or hardcoded symbols/timeframes.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Universal Strategy, Symbol, Timeframe & Risk-Config Agnosticism:** Every `template` and `custom_dsl` strategy (including multi-timeframe `HigherTimeframeEMA` rules, SMC/VWAP/ATR%ile `v2` indicators, imported JSONs, or `vN+1` tuned versions) MUST flow through the identical deployment pipeline across any MT5 symbol (`canonical_symbol → broker_symbol` alias), any supported timeframe (`M5`, `M15`, `M30`, `H1`, `H4`, `D1`), and every Spec `010` `RiskConfig` (`sl_mode: atr_multiple | pips`, `tp_mode: rr_multiple | atr_multiple | pips`, `sizing_mode: fixed_lots | risk_pct_equity | risk_usd_fixed`, optional `be_trigger_r`, `trail_mode: none | atr | r_multiple`) and `ExecutionGuards`.
- **End-to-End Config Inheritance & Version Immutability:** Creating a deployment from any completed Spec `010` backtest run (`POST /deployments/from-backtest/{run_id}` or `baseline_backtest_run_id`) auto-inherits `(strategy_id, strategy_version_id, canonical_symbol, timeframe, risk_config, execution_guards, baseline_backtest_run_id)`. If the backtest used unsaved `params_override`, the pipeline requires saving an immutable `vN+1` strategy version first so deployed rules are 100% reproducible.
- **Unified Readiness Gate & Automatic Warmup Backfill:** Enforce Spec `014` `promotion-readiness` uniformly for **both** `template` and `custom_dsl` strategies before `broker_demo` start; dynamically inspect `warmup_bars` from `strategies` (`/internal/resolve`) and auto-trigger `mt5-bridge` `FETCH_CANDLES` if `(broker_symbol, timeframe)` lacks sufficient closed history.
- **First-Class `broker_demo` Mode:** Add `DeploymentMode.BROKER_DEMO` (`DEMO_RUNNING`) distinct from `SIM_PAPER` (in-memory sandbox) and `LIVE` (real capital), hard-locked at both backend and MQL5 EA levels to `trade_mode == "demo"`.
- **Autonomous Closed-Bar Runner (`ExecutionRunnerLoop`):** Background worker in `execution` (`8008`) with distributed MongoDB lease lock that evaluates closed bars once per bar timestamp (`bar.time > last_evaluated_bar_time`) and manages open positions continuously without manual `/step` calls.
- **100% Spec `010` Risk, Guard & Exit Parity (`Decimal`):** Exact dynamic sizing from live MT5 `equity`, `tick_value`, `tick_size`, `volume_min/step/max`; pre-entry `ExecutionGuards`; active Break-Even and trailing-stop management via monotonic `MODIFY_SL_TP`.
- **EA v2.1 Hardening (`TradingJournalBridge.mq5`):** `AllowRealAccountExecution = false` default lock, dynamic multi-TF streaming (`StreamTimeframes`), enriched `SymbolSpec` quote telemetry, and `magic_number`-scoped `FLATTEN_ALL` + position reporting.
- **Automatic Pre-Step Reconciliation, Timeframe-Aware Staleness & Drift Monitor:** Reconcile pending commands/positions before every cycle, skip closed weekends cleanly, enforce a 7-check `PreflightReport`, and surface live Backtest-vs-Demo `ParityDriftReport`.

**Non-goals**
- Weakening `Mandate` (`consent_phrase`), `HALT`, or `min_paper_trades` for `LIVE` real-money promotion.
- Executing orders on `trade_mode == "real"` accounts inside `broker_demo` mode.
- Adding non-MT5 broker adapters (cTrader, IBKR, FIX) or MQL5 DLL dependencies in v1.

**Anti-goals**
- Hardcoding any strategy key, indicator parameter, symbol name (`XAUUSD`), timeframe (`H1`), or fixed exit rule (`BE=1.5R` / `2.0 ATR`) inside `execution` or `TradingJournalBridge.mq5`.
- Allowing a `broker_demo` deployment to run with stale/unsaved `params_override` that do not match the pinned `strategy_version_id`.
- Sending any order if `mt5-bridge` reports `trade_mode != "demo"`.
- Re-entering duplicate trades on repeated ticks within the same closed bar, widening an active SL, or touching manual/sibling positions (`magic_number` mismatch).

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `domain/` stays pure Python (`stdlib` + `Decimal` only — `sizing.py`, `position_manager.py`, `parity.py`, `preflight.py`); MongoDB leases, HTTP calls, and async runner loops stay in `adapters/outbound/` and `application/`.
- **Multi-tenancy & Isolation (`.agents/rules/security.md`):** Every deployment, `DemoMandate`, `PositionManagementState`, and `ParityDriftReport` is scoped by `user_id`; cross-tenant queries return `404 NOT_FOUND`. `discovery_sandbox` accounts (`Spec 015`) remain blocked from `execution` (`403 SANDBOX_EXECUTION_FORBIDDEN`).
- **MQL5 No-DLL Constraint (`docs/integrations/README.md`):** `TradingJournalBridge.mq5` v2.1 uses native `WebRequest` + MQL5 `stdlib` only; contract constants stay covered by `services/mt5-bridge/tests/unit/test_ea_contract.py`.
- **Audit & Observability (`Spec 009`):** Record `audit_events` (`8010`) for `execution.demo_started`, `execution.demo_order_queued`, `execution.demo_sl_modified`, `execution.demo_daily_loss_paused`, `execution.demo_mode_violation`, and `execution.demo_flattened`.
- **API contracts (`.agents/rules/api-contracts.md`):** `trading_shared` `ok(...)` / `AppError` envelopes, `snake_case` JSON, UTC ISO-8601 `Z`, decimal strings for prices/lots/money.

## 4. Research (Codebase Gap Audit)

| Component | Current State (`dev`) | Pipeline Gap for Any User Strategy | Spec `016` Upgrade | Verdict |
|---|---|---|---|---|
| Strategy → Execution Handoff | `CreateDeployment` accepts only `strategy_id`, `version_id`, `symbol`, `timeframe` | Drops backtest's `RiskConfig`, `ExecutionGuards`, `baseline_run_id`; no unified `promotion-readiness` on templates | `from-backtest/{run_id}` auto-inheritance + version immutability guard + unified `promotion-readiness` | **Adopted** |
| `PaperBrokerGateway` | In-memory dict, hardcoded `1.10000` fill | Never routes to MT5 Demo account | Keep as `sim_paper`; route `broker_demo` via `Mt5BridgeBrokerGateway` locked to `trade_mode="demo"` | **Adopted** |
| `StepDeployment` | Manual HTTP `POST /step` only | No autonomous bar-close loop or auto-reconcile | `ExecutionRunnerLoop` with distributed Mongo lease + auto-reconcile pre-step | **Adopted** |
| `EvaluateVersion` + `StepDeployment` | Fixed `0.10` lots, static SL/TP, no BE/trail | Ignores all Spec `010` sizing modes, SL/TP modes, spread guards, BE, and trailing stops | Domain `sizing.py` + `position_manager.py` honoring any deployment `RiskConfig` & `ExecutionGuards` | **Adopted** |
| `TradingJournalBridge.mq5` v2.0 | Single `StreamTimeframe`, no real-account lock, `FLATTEN_ALL` lacks `magic` filter | Breaks multi-strategy / multi-TF deployments, lacks `tick_value`/`stops_level`, risks touching manual trades | EA v2.1 (`AllowRealAccountExecution=false`, `StreamTimeframes`, `magic`-scoped actions, dynamic `FETCH_CANDLES`) | **Adopted** |
| `AssessDataQuality` | Fixed `max_stale_seconds=300` | False-positives on `H1`/`H4`/`D1` bars and FX weekends | Timeframe-aware TTL + market-hours calendar check (`Fri 22:00`–`Sun 22:00 UTC`) | **Adopted** |

## 5. Approaches

1. **Universal Strategy-Agnostic Pipeline (`from-backtest` Handoff + `broker_demo` Runner + Spec `010` Parity + EA v2.1) (Chosen):**
   - *Pros:* Single source of truth for any `template` or `custom_dsl` strategy (`003`/`014`) and any `RiskConfig` (`010`); works for every symbol/timeframe; enforces demo-only isolation at both server and EA; provides end-to-end backtest-to-demo drift verification.
   - *Cons:* Requires upgrading `TradingJournalBridge.mq5` (v2.1) and running an async runner task inside `execution`.
2. **Reuse `LIVE` Mode with `expected_trade_mode="demo"` and External Cron Calling `/step`:**
   - *Pros:* Minimal schema change.
   - *Cons:* Conflates demo validation with real-capital `LIVE`, lacks `RiskConfig`/BE/trail parity, lacks distributed idempotency locks, and lacks drift tracking. *Rejected.*
3. **Transpile Spec `014` Rules into Standalone MQL5 EA Code:**
   - *Pros:* Runs inside MT5 without backend calls.
   - *Cons:* Duplicates 14 causal indicators in MQL5, cannot support templates/updates uniformly, breaks `003`/`010`/`014` parity, and bypasses centralized `HALT` and audit trail. *Rejected.*

## 6. Design

### 6.0 End-to-End Pipeline Flow (Any Strategy)

```text
[1. Build / Select]     /strategies or /strategies/builder -> template OR custom_dsl (vN)
        │
        ▼
[2. Rigor Backtest]     POST /backtester/runs (Spec 010: RiskConfig + ExecutionGuards + IS/OOS or WF)
        │               └─ if params_override tuned -> save immutable StrategyVersion vN+1
        ▼
[3. Readiness Gate]     check_promotion_readiness (enforced uniformly for template AND custom_dsl)
        │
        ▼
[4. Deploy Handoff]     POST /execution/deployments/from-backtest/{run_id}
        │               └─ snaps strategy_version_id, RiskConfig, ExecutionGuards, canonical->broker symbol
        ▼
[5. 7-Check Preflight]  EA heartbeat + trade_mode=demo + order exec + symbol + dynamic warmup_bars (FETCH_CANDLES) + readiness + HALT clear
        │
        ▼
[6. Broker-Demo Loop]   ExecutionRunnerLoop (closed-bar entries + continuous BE/ATR/R-trail + auto-reconcile)
        │
        ▼
[7. Drift & Promote]    GET /execution/deployments/{id}/parity -> after >= min_paper_trades -> optional Promote Live (003 Mandate)
```

### 6.1 Domain Model (`execution_service/domain/`)

- **`DeploymentMode`:** `SIM_PAPER = "sim_paper"` *(backward-compat alias `"paper"`)*, `BROKER_DEMO = "broker_demo"`, `LIVE = "live"`.
- **`DeploymentStatus`:** adds `DEMO_RUNNING = "demo_running"`.
- **`Deployment` extensions:**
  - `canonical_symbol: str`, `broker_symbol: str` (defaults to `canonical_symbol`; e.g., `XAUUSD` → `GOLD`, `NAS100` → `US100Cash`), `magic_number: int` (deterministic hash per `deployment.id` in `200000..999999`).
  - `baseline_backtest_run_id: str | None`, `risk_config: RiskConfig | None`, `execution_guards: ExecutionGuards | None`, `required_warmup_bars: int`.
  - `demo_mandate: DemoMandate | None` (`max_daily_loss_usd`, `max_position_lots`, `max_open_positions`, `max_consecutive_losses`, `auto_pause_on_breach: bool`).
  - `last_evaluated_bar_time: datetime | None`, `last_managed_at: datetime | None`, `runner_error: str | None`.
- **`PositionManagementState` (`deployment_positions`):**
  - `deployment_id`, `position_ticket`, `symbol`, `side`, `entry_price`, `initial_sl`, `initial_risk_dist`, `current_sl`, `current_tp`, `be_triggered: bool`, `be_triggered_at: datetime | None`, `last_modify_command_id: str | None`.
- **`PreflightReport`:** 7 checks (`ea_heartbeat_fresh`, `trade_mode_is_demo`, `order_execution_enabled`, `broker_symbol_verified`, `warmup_bars_ready`, `promotion_readiness_passed`, `kill_switch_clear`), `ready: bool`, `required_warmup_bars: int`, `available_bars: int`, `blocking_reasons: list[str]`.
- **`ParityDriftReport`:** Compares any baseline `BacktestRun` (`trades`, `win_rate_pct`, `avg_r`, `expectancy_r`, `profit_factor`, `assumed_spread_points`, `assumed_slippage_points`, `return_pct`, `max_drawdown_pct`) vs. Broker-Demo realized `deals` + `execution_events` (`actual_avg_spread_points`, `actual_avg_slippage_points`, `fill_rate_pct`, `status: Literal["in_sync", "mild_drift", "high_drift"]`).

### 6.2 Autonomous Runner Loop & Idempotency

`ExecutionRunnerLoop` runs as a lifespan background task in `execution` (`tick_interval_seconds = 10` configurable):
1. Queries deployments in `DEMO_RUNNING` or `LIVE_RUNNING`; acquires short-lived MongoDB lease (`lease_ttl_seconds = 25`, `owner_instance_id`) so duplicate workers never double-step.
2. Checks global `KillSwitch` (`HALT`); skips if active.
3. **Auto-Reconcile:** Resolves any `pending_commands` and verifies MT5 open positions filtered by `magic_number` (if `broker_demo` sees `account.trade_mode != "demo"`, pauses immediately and logs `execution.demo_mode_violation`).
4. **Market-Hours & Staleness Check:** If `quote.market_open == false` or within weekend closure, skips cleanly without tripping circuit breaker; applies timeframe-aware staleness TTL based on `deployment.timeframe` (`M5..D1`).
5. **Continuous Position Management (every tick when positions open):** Evaluates `PositionManager` against latest closed bar `ATR(14)` + live bid/ask using the deployment's snapped `RiskConfig` (`be_trigger_r`, `be_offset_pips`, `trail_mode`, `trail_atr_mult`, `trail_r_mult`); queues `MODIFY_SL_TP` only when `new_sl` strictly improves protection (`BUY: new_sl > current_sl + tick_size`, `SELL: new_sl < current_sl - tick_size`) and respects MT5 `stops_level`.
6. **Closed-Bar Signal Evaluation (once per new closed bar):** Runs only when `latest_closed_bar.time > deployment.last_evaluated_bar_time`. Fetches `>= required_warmup_bars` closed bars (plus HTF bars if strategy uses `HigherTimeframeEMA`), evaluates `EvaluateVersion`, enforces `ExecutionGuards` (`session_start_utc/end_utc`, `max_spread_pips`, `max_spread_to_sl_ratio`), computes SL/TP/lots via `sizing.py`, and queues `OPEN_MARKET` / `CLOSE_POSITION` with deterministic `command_id = "{dep_id}:{bar_iso}:{side}"`.

### 6.3 Risk Sizing & Exit Parity Math (`execution_service/domain/sizing.py` & `position_manager.py`)

Pure `Decimal` parity honoring **all** Spec `010` `RiskConfig` modes for any strategy:
- **SL/TP resolution:** Supports `sl_mode` (`atr_multiple | pips`) and `tp_mode` (`rr_multiple | atr_multiple | pips`), falling back cleanly to strategy-emitted `sl`/`tp` when `risk_config` is `None`.
- **Position sizing (`sizing_mode`):**
  - `fixed_lots`: uses `risk_config.fixed_lots` directly.
  - `risk_usd_fixed`: `risk_budget_usd = risk_config.risk_usd`.
  - `risk_pct_equity`: `risk_budget_usd = account_equity * risk_config.risk_pct / Decimal("100")`.
  - For both risk-budget modes: `sl_ticks = sl_distance / quote.tick_size`, `loss_per_lot_usd = sl_ticks * quote.tick_value`, `raw_lots = risk_budget_usd / loss_per_lot_usd`, quantized down to `volume_step`. If `raw_lots < volume_min`, emit `SKIPPED_RISK_TOO_SMALL` (no silent clamp-up above risk budget); otherwise clamp to `min(volume_max, demo_mandate.max_position_lots)`.
- **Exit management (`position_manager.py`):** Supports `be_trigger_r` + `be_offset_pips`, `trail_mode == "none"`, `trail_mode == "atr"` (`trail_atr_mult`), and `trail_mode == "r_multiple"` (`trail_r_mult`) — zero hardcoded exit multipliers.

### 6.4 MQL5 EA v2.1 Contract (`TradingJournalBridge.mq5`)

- New inputs:
  - `input bool AllowRealAccountExecution = false;` — if `EnableOrderExecution && !AllowRealAccountExecution && AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL`, EA blocks all order/modify/flatten commands and rejects with `"Real account execution locked (AllowRealAccountExecution=false)"`.
  - `input string StreamTimeframes = "M15,H1";` — comma-separated multi-timeframe list dynamically covering active deployments (fallback to `StreamTimeframe`).
- Heartbeat payload adds `order_execution_enabled: bool`, `allow_real_execution: bool`.
- Quote payload (`/ingest/market`) adds `contract_size`, `tick_size`, `tick_value`, `stops_level`, `freeze_level`, `market_open`.
- `FLATTEN_ALL` and `/ingest/positions` add/respect optional `magic` field (`magic > 0` closes/filters only positions with matching `POSITION_MAGIC`).

### 6.5 HTTP API Endpoints

- **`execution` (`8008`, `/api/v1/execution`):**
  - `POST /deployments` — accepts optional `mode_target: "sim_paper" | "broker_demo"`, `broker_symbol`, `baseline_backtest_run_id`, `risk_config`, `execution_guards`.
  - `POST /deployments/from-backtest/{run_id}` — 1-click pipeline handoff: validates run belongs to `user_id`, verifies no unsaved `params_override` drift (returns `409 VERSION_SAVE_REQUIRED` if unsaved overrides differ from `strategy_version_id`), auto-populates `strategy_id`, `strategy_version_id`, `canonical_symbol`, `timeframe`, `risk_config`, `execution_guards`, and `required_warmup_bars`.
  - `GET /deployments/{deployment_id}/preflight` — returns `PreflightReport` (including `required_warmup_bars` vs. `available_bars`).
  - `POST /deployments/{deployment_id}/preflight/sync-candles` — triggers `mt5-bridge` `FETCH_CANDLES` for `(broker_symbol, timeframe)` (and any HTF timeframe used by the strategy) to satisfy `warmup_bars`.
  - `POST /deployments/{deployment_id}/start-broker-demo` — requires passing `PreflightReport` + `DemoMandate` payload; sets `DEMO_RUNNING`.
  - `POST /deployments/{deployment_id}/flatten` — queues `FLATTEN_ALL` scoped to `deployment.magic_number` and pauses deployment.
  - `GET /deployments/{deployment_id}/parity` — returns `ParityDriftReport`.
- **`mt5-bridge` (`8005`, `/api/v1/mt5-bridge`):**
  - `GET /accounts/{account_ref}/symbols` — returns streamed symbols + live `contract_size`, `tick_size`, `tick_value`, `spread_points`, `trade_mode`.

### 6.6 Security, Multi-Tenancy & Audit (`Spec 009`)

- Dual demo lock: `broker_demo` refuses execution if `account.trade_mode != "demo"` (backend) AND EA refuses if `AllowRealAccountExecution == false` (terminal).
- Daily loss & consecutive-loss circuit breaker: `auto_pause_on_breach` transitions deployment to `PAUSED` and logs `execution.demo_daily_loss_paused`.
- Cross-tenant deployment/parity/preflight lookups return `404`.

## 7. Locked Decisions (`D1–D4` approved by owner on 2026-12-18)

- **D1 — Paper Trade Credit Target (`LIVE` Promotion Gate) [LOCKED]:** `broker_demo` closed trades count 1-for-1 toward `Deployment.min_paper_trades` (default `20` for `broker_demo` deployments); `sim_paper` trades NEVER count toward `LIVE` real-capital promotion.
- **D2 — Undersized Trade Behavior (`raw_lots < volume_min`) [LOCKED]:** Strict skip (`SKIPPED_RISK_TOO_SMALL`) by default (100% parity with Spec `010`), plus an explicit opt-in `allow_min_lot_floor_override: bool = False` toggle on `Deployment` / `DemoMandate`.
- **D3 — Multiple Concurrent Demo Bots [LOCKED]:** Multiple concurrent `broker_demo` deployments across different strategies, symbols, or timeframes are allowed on one MT5 Demo account, strictly isolated by deterministic per-deployment `magic_number` (`200000..999999`) and bounded by combined `max_open_positions`.
- **D4 — EA Execution Toggle UX [LOCKED]:** `TradingJournalBridge.mq5` v2.1 exposes dual safety inputs `AllowDemoExecution = true` and `AllowRealAccountExecution = false` so traders can attach the EA safely for MT5 Demo out of the box without exposing Real accounts.

## 8. Done when (Acceptance Criteria)

1. **Template E2E:** A user creates any `template` strategy (e.g., `ema_atr_trend`), runs a Spec `010` backtest (`fixed_lots`, no BE/trail), launches `MT5 DEMO` via `from-backtest/{run_id}`, passes all 7 preflight checks, and verifies autonomous closed-bar evaluation on MT5 Demo.
2. **Custom DSL Builder E2E:** A user creates a brand-new `custom_dsl` strategy in `/strategies/builder` (any indicators/blueprint), tunes parameters, saves immutable `vN+1` when prompted, runs a Spec `010` backtest (`risk_pct_equity`, `BE` + `ATR` trail), deploys via `from-backtest/{run_id}` with broker symbol alias (e.g., `XAUUSD → GOLD`), and verifies autonomous entry + monotonic `MODIFY_SL_TP` BE/trailing on MT5 Demo.
3. Attempting `start-broker-demo` against a `trade_mode == "real"` account fails with `409 ACCOUNT_MODE_MISMATCH` and logs `execution.demo_mode_violation`.
4. `ExecutionRunnerLoop` never duplicates orders on repeated ticks within one bar, respects `ExecutionGuards`, and handles closed weekends without tripping `StaleMarketData`.
5. `PreflightReport` dynamically checks strategy `warmup_bars` and can auto-sync missing bars via `FETCH_CANDLES` (including HTF dependencies).
6. `ParityDriftReport` compares realized MT5 Demo fills/spread/slippage/Avg-R against the baseline backtest run.
7. Cross-tenant requests return `404`; `discovery_sandbox` accounts receive `403`.
8. Backend (`pytest`, `ruff`) and MQL5 contract (`test_ea_contract.py`) + Frontend (`vitest`, `nuxi typecheck`, `npm run build`, EN/ES i18n) suites pass with zero regressions.
