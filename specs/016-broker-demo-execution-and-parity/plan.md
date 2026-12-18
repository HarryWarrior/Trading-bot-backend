# 016 — Universal Strategy-to-Broker-Demo Execution Pipeline Implementation Plan

**Goal:** Enable any strategy (`template` or `custom_dsl`, any symbol, any timeframe `M5..D1`, and any Spec `010` `RiskConfig`/`ExecutionGuards`) to deploy 1-click from its validated backtest onto an isolated MT5 Demo account (`broker_demo`) with autonomous closed-bar execution, exact risk/BE/trailing parity, EA v2.1 demo locks, and a live Backtest-vs-Demo Drift Monitor.
**Architecture:** Pure `Decimal` domain modules (`sizing.py`, `position_manager.py`, `preflight.py`, `parity.py`) inside `execution` compute sizing, guards, and monotonic SL updates independently of I/O. `ExecutionRunnerLoop` acquires distributed MongoDB leases to auto-reconcile, manage open positions continuously, and evaluate closed bars once per timestamp via `strategies`, routing commands through `mt5-bridge` to `TradingJournalBridge.mq5` v2.1 locked to `trade_mode == "demo"`.
**Spec:** `specs/016-broker-demo-execution-and-parity/design.md`

## Global constraints

- Hexagonal boundaries: `domain/` (`stdlib` + `Decimal` only; zero Motor/FastAPI/httpx imports).
- Multi-tenancy: cross-tenant lookups return `404`; `discovery_sandbox` JWTs (`account_kind="discovery_sandbox"`) receive `403`.
- Dual demo lock: `broker_demo` MUST reject any MT5 account where `trade_mode != "demo"` (`409 ACCOUNT_MODE_MISMATCH`), and EA v2.1 defaults `AllowDemoExecution=true`, `AllowRealAccountExecution=false`.
- Strategy agnosticism: zero hardcoded strategy keys, symbols, timeframes, or exit multipliers inside `execution` or EA v2.1.
- MQL5 no-DLL rule: native `WebRequest` only; keep `tests/unit/test_ea_contract.py` in sync.

## Review focus

- Duplicate order prevention across repeated runner ticks on the same closed `H1`/`H4`/`D1` bar.
- Accurate MT5 `tick_value`/`tick_size` sizing across FX, `JPY`, `GOLD`/`XAUUSD`, and indices (`US100Cash`/`US30Cash`), plus `SKIPPED_RISK_TOO_SMALL` vs `allow_min_lot_floor_override`.
- Monotonic SL updates (`MODIFY_SL_TP`) respecting MT5 `stops_level` without ever widening SL.
- Closed-weekend and `H1`/`D1` bar cadence not triggering false `StaleMarketData` or circuit-breaker trips.
- Unsaved `params_override` blocked (`409 VERSION_SAVE_REQUIRED`) before creating a deployment from a backtest.

---

### Task 1: Pure Domain Parity Engine (`sizing`, `position_manager`, `preflight`, `parity`)

**Files:**
- Create: `services/execution/src/execution_service/domain/sizing.py`
- Create: `services/execution/src/execution_service/domain/position_manager.py`
- Create: `services/execution/src/execution_service/domain/preflight.py`
- Create: `services/execution/src/execution_service/domain/parity.py`
- Modify: `services/execution/src/execution_service/domain/circuit_breaker.py`
- Test: `services/execution/tests/unit/test_sizing_and_guards.py`
- Test: `services/execution/tests/unit/test_position_manager.py`
- Test: `services/execution/tests/unit/test_preflight_and_parity.py`

**Interfaces:**
- Consumes: `RiskConfig`, `ExecutionGuards`, `MarketConstraint`, `AccountInfo`, `SymbolQuote`
- Produces: `resolve_sl_tp_distances`, `compute_order_volume`, `evaluate_execution_guards`, `evaluate_position_management`, `evaluate_preflight`, `compute_parity_drift`, `assess_data_quality_for_timeframe`

- [ ] **Step 1:** Write failing unit tests asserting exact `Decimal` sizing for `fixed_lots`, `risk_pct_equity`, and `risk_usd_fixed` across `EURUSD`, `USDJPY`, `GOLD`, and `US100Cash` (`tick_value`/`tick_size`), `SKIPPED_RISK_TOO_SMALL` vs `allow_min_lot_floor_override`, `ExecutionGuards` (`max_spread_to_sl_ratio`), monotonic BE (`be_trigger_r`, `be_offset_pips`) + `atr`/`r_multiple` trailing + `stops_level` clamp, weekend/timeframe staleness, 7-check `PreflightReport`, and `ParityDriftReport`.
- [ ] **Step 2:** Run `pytest services/execution/tests/unit/test_sizing_and_guards.py services/execution/tests/unit/test_position_manager.py services/execution/tests/unit/test_preflight_and_parity.py -v` → FAIL (`ImportError` / missing modules).
- [ ] **Step 3:** Implement `sizing.py`, `position_manager.py`, `preflight.py`, `parity.py`, and timeframe/market-hours awareness in `circuit_breaker.py`.
- [ ] **Step 4:** Run unit tests → PASS. `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-016): add pure domain sizing, position manager, preflight, and parity engine`.

---

### Task 2: `DeploymentMode.BROKER_DEMO`, `from-backtest` Handoff & Unified Readiness

**Files:**
- Modify: `services/execution/src/execution_service/domain/deployment.py`
- Modify: `services/execution/src/execution_service/domain/errors.py`
- Modify: `services/execution/src/execution_service/application/ports/execution_ports.py`
- Modify: `services/execution/src/execution_service/application/use_cases/coordinator.py`
- Modify: `services/execution/src/execution_service/adapters/outbound/http_gateways.py`
- Modify: `services/execution/src/execution_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/execution/src/execution_service/adapters/inbound/http/schemas.py`
- Modify: `services/execution/src/execution_service/adapters/inbound/http/router.py`
- Test: `services/execution/tests/unit/test_broker_demo_lifecycle.py`
- Test: `services/execution/tests/integration/test_execution_api_demo.py`

**Interfaces:**
- Consumes: Task 1 domain helpers, `backtester` (`GET /runs/{id}` + `GET /internal/runs/rigor`), `strategies` (`/internal/resolve` + `/internal/promotion-readiness`)
- Produces: `CreateDeploymentFromBacktest`, `GetDeploymentPreflight`, `SyncPreflightWarmupCandles`, `StartBrokerDemo`, `FlattenDeployment`, `GetDeploymentParity`, `sim_paper` vs `broker_demo` `min_paper_trades` accounting

- [ ] **Step 1:** Write failing unit/integration tests for: `POST /deployments/from-backtest/{run_id}` auto-inheriting `RiskConfig`/`ExecutionGuards`/`warmup_bars` and returning `409 VERSION_SAVE_REQUIRED` when `params_override` differs from pinned version; unified `promotion-readiness` check on `template` AND `custom_dsl`; `start-broker-demo` rejecting `trade_mode="real"` (`409 ACCOUNT_MODE_MISMATCH`) and `discovery_sandbox` (`403`); `sim_paper` NOT incrementing `LIVE`-eligible `paper_trades_count` while `broker_demo` DOES; deterministic `magic_number` allocation; and `404` cross-tenant isolation.
- [ ] **Step 2:** Run `pytest services/execution/tests -v` → FAIL.
- [ ] **Step 3:** Implement `DeploymentMode.BROKER_DEMO`, `DemoMandate`, `PositionManagementState`, `BacktesterGateway` port/adapter, unified readiness check, new endpoints, and `Spec 009` audit events (`execution.demo_*`).
- [ ] **Step 4:** Run tests → PASS. `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-016): add broker_demo lifecycle, from-backtest handoff, and preflight/parity endpoints`.

---

### Task 3: Autonomous Closed-Bar Runner (`ExecutionRunnerLoop`) & Distributed Lease

**Files:**
- Create: `services/execution/src/execution_service/application/use_cases/runner.py`
- Create: `services/execution/src/execution_service/adapters/outbound/mongo_leases.py`
- Modify: `services/execution/src/execution_service/application/use_cases/coordinator.py`
- Modify: `services/execution/src/execution_service/bootstrap.py`
- Modify: `services/execution/src/execution_service/main.py`
- Modify: `services/execution/src/execution_service/settings.py`
- Test: `services/execution/tests/unit/test_runner_loop.py`

**Interfaces:**
- Consumes: `StepDeployment` (upgraded with `sizing.py` + `position_manager.py` + pre-step `ReconcileDeployment`), `LeaseRepository`
- Produces: `ExecutionRunnerLoop` lifespan worker with configurable `runner_tick_seconds` and `runner_enabled` setting

- [ ] **Step 1:** Write failing tests verifying: runner lease prevents concurrent duplicate execution; repeated ticks on the same `last_evaluated_bar_time` trigger position management (`BE` / `ATR` / `R` trailing `MODIFY_SL_TP`) WITHOUT duplicating entry orders; `ExecutionGuards` (`max_spread_to_sl_ratio`) blocks wide-spread entries; closed weekend skips without incrementing circuit breaker failures; `daily_realized_loss_usd >= max_daily_loss_usd` auto-pauses and emits `execution.demo_daily_loss_paused`.
- [ ] **Step 2:** Run `pytest services/execution/tests/unit/test_runner_loop.py -v` → FAIL.
- [ ] **Step 3:** Implement `MongoLeaseRepository`, `ExecutionRunnerLoop`, pre-step auto-reconcile, continuous SL management + closed-bar entry evaluation in `StepDeployment`, and lifespan wiring in `main.py`.
- [ ] **Step 4:** Run tests → PASS. `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-016): add autonomous closed-bar runner loop with lease locking and SL parity`.

---

### Task 4: `mt5-bridge` Symbol Discovery & `TradingJournalBridge.mq5` v2.1 Hardening

**Files:**
- Modify: `services/mt5-bridge/src/mt5_bridge_service/domain/models.py`
- Modify: `services/mt5-bridge/src/mt5_bridge_service/adapters/inbound/http/schemas.py`
- Modify: `services/mt5-bridge/src/mt5_bridge_service/adapters/inbound/http/router.py`
- Modify: `services/mt5-bridge/src/mt5_bridge_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/mt5-bridge/ea/TradingJournalBridge.mq5`
- Modify: `services/mt5-bridge/tests/unit/test_ea_contract.py`
- Test: `services/mt5-bridge/tests/integration/test_bridge_symbols_and_magic.py`

**Interfaces:**
- Consumes: EA v2.1 heartbeat + quote payloads
- Produces: `GET /api/v1/mt5-bridge/accounts/{account_ref}/symbols`, enriched `LiveQuote` (`contract_size`, `tick_size`, `tick_value`, `stops_level`, `freeze_level`, `market_open`), `magic`-scoped `FLATTEN_ALL`/positions, and EA v2.1 `AllowDemoExecution` / `AllowRealAccountExecution` locks

- [ ] **Step 1:** Write failing unit/contract/integration tests asserting: `GET /accounts/{ref}/symbols` returns live broker specs (`404` cross-tenant); `LiveQuote` preserves `tick_value`, `contract_size`, `stops_level`, `market_open`; `FLATTEN_ALL` accepts optional `magic`; and `test_ea_contract.py` asserts `AllowDemoExecution`, `AllowRealAccountExecution`, `StreamTimeframes`, and `magic` handling in `TradingJournalBridge.mq5`.
- [ ] **Step 2:** Run `pytest services/mt5-bridge/tests -v` → FAIL.
- [ ] **Step 3:** Implement `mt5-bridge` schema/domain/repo/router updates and update `TradingJournalBridge.mq5` to v2.1 (`#property version "2.10"`).
- [ ] **Step 4:** Run tests → PASS. `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-016): upgrade mt5-bridge and TradingJournalBridge.mq5 v2.1 for demo lock and multi-TF telemetry`.

---

### Task 5: Multi-Strategy Acceptance Matrix, Regressions & Changelog

**Files:**
- Create: `tests/acceptance/test_spec016_universal_demo_pipeline.py`
- Modify: `CHANGELOG.md` (via `python scripts/update_changelog.py`)

- [ ] **Step 1:** Write failing cross-service acceptance tests verifying TWO completely distinct E2E paths: (a) a `template` strategy (`ema_atr_trend`, `fixed_lots`, `EURUSD`, `M15`, no BE/trail) and (b) a newly created `custom_dsl` strategy (`risk_pct_equity`, `BE=1.5R`, `ATR` trail, `XAUUSD -> GOLD`, `H1`), plus real-account `409` denial, `403` sandbox denial, and `404` isolation.
- [ ] **Step 2:** Run `pytest tests/acceptance/test_spec016_universal_demo_pipeline.py -v` → FAIL/PASS check and fix any integration glue.
- [ ] **Step 3:** Run full backend verification: `pytest libs/shared/tests services tests -q -rs`, `ruff check .`, `ruff format --check .`, and `python scripts/update_changelog.py`.
- [ ] **Step 4:** Update `specs/016-broker-demo-execution-and-parity/design.md` status to `done` upon QA Go.

## Rulings

1. **`mt5-bridge` layout:** `mt5-bridge` splits domain models into `domain/{account,command,market}.py` and Mongo adapters into `adapters/outbound/{mongo_accounts,mongo_commands,mongo_markets}.py` (with fakes in `services/mt5-bridge/tests/conftest.py`). All Spec 016 changes follow this layout.
2. **Changelog location:** `docs/CHANGELOG.md` is the canonical changelog (`scripts/update_changelog.py`).
3. **Acceptance suite location:** Cross-service acceptance tests live in `tests/acceptance_services/` using `harness.py`. Spec 016 acceptance matrix placed at `tests/acceptance_services/test_spec016_universal_demo_pipeline.py` (with `harness.py` wiring `BacktesterHttpGateway` and `runner_enabled=False` for deterministic `runner_loop.run_once()`).
4. **`account_kind` claim (`Spec 015` sandbox isolation):** Added `account_kind: str = "standard"` to `trading_shared.auth.CurrentUser` and parsed optional `claims.get("account_kind")` in `decode_access_token`; `execution` `_current_user` enforces `403 SANDBOX_EXECUTION_FORBIDDEN` when `user.account_kind == "discovery_sandbox"`.
5. **`backtester` internal run-detail endpoint:** Added `GET /api/v1/backtester/internal/runs/{run_id}?user_id=...` guarded by `_require_service_key` returning `RunEnvelope` (`404` on missing or cross-tenant).
6. **Warmup & HTF extraction:** `strategies` `check_promotion_readiness` already supports both `template` and `custom_dsl`, and `StrategyVersionOut` includes `warmup_bars`. `execution` falls back to `max((*_period), default=20) + 5` when `warmup_bars <= 0` and extracts `HigherTimeframeEMA` `params.htf` values into `required_htf_timeframes`.
7. **Hedging reconciliation isolation (D3):** `reconcile_positions` supports `strict_magic: bool = False` (`True` in `broker_demo`) so sibling bots with `TB:` comments on the same MT5 Demo account never trigger false `BookMismatch`.
8. **No-fake-data guard compliance:** Production `.py` files under `services/` and `libs/` contain zero `random`/`np.random` or literal `10000`/`25000` constants (`tests/test_no_fake_data_guard.py`).
9. **D1 `sim_paper` accounting & legacy test updates:** `sim_paper` / `paper` increments `sim_paper_trades_count` and never counts toward `LIVE`-eligible `paper_trades_count`; only `broker_demo` closed trades increment `paper_trades_count` 1-for-1. Updated `services/execution/tests/integration/test_execution_api.py`, `tests/acceptance_services/test_custom_strategy_builder_flow.py`, and `tests/acceptance_services/test_strategy_backtest_live_flow.py` accordingly.
10. **Hexagonal boundaries:** `execution_service/domain/` and `application/` maintain zero framework/driver imports (`test_architecture.py`).
11. **Unified readiness scope:** `StartPaper` preserves `_enforce_custom_dsl_readiness` for `custom_dsl` backward compatibility, while `GetDeploymentPreflight` and `StartBrokerDemo` enforce `strategies.check_promotion_readiness` uniformly for both `template` and `custom_dsl`.
12. **Modular application use cases:** Added `demo_pipeline.py` (re-exported in `coordinator.py`) and `demo_step.py` (called by `StepDeployment`) alongside `runner.py` to keep `coordinator.py` readable and single-purpose.
