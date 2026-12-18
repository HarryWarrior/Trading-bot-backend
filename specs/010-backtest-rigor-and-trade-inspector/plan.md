# 010 — Backtest Rigor & Lazy Trade Inspector Implementation Plan

**Goal:** Upgrade `strategies` and `backtester` to institutional-grade causal FX/CFD simulation, OHLCV integrity validation, automated empirical benchmarking, cost-sensitivity sweeps, period stability / DSR, and bounded lazy trade chart inspection (`<= 200` bars).
**Architecture:** Preserves strict hexagonal separation (`adapters -> application -> domain`) across `services/strategies` and `services/backtester`. All domain math uses `Decimal` and pure-Python deterministic `SplitMix64` PRNG without synthetic data or framework imports in inner layers; simulated trades and benchmark bundles persist to dedicated MongoDB collections (`backtest_trades`, `backtest_benchmarks`) scoped by `user_id`.
**Spec:** `specs/010-backtest-rigor-and-trade-inspector/design.md`

## Global constraints

- Hexagonal rule: `domain/` and `application/` never import `fastapi`, `starlette`, `motor`, `pymongo`, `pydantic_settings`, or `httpx`.
- No fake data guard: never use `random`, `np.random`, `Math.random`, or bare `10000`/`25000` literals in `services/` or `libs/`.
- Multi-tenancy: every repository read/write scopes by `user_id`; cross-tenant or unknown `run_id` / `trade_number` returns `404 NOT_FOUND`.
- Intrabar causality: SL-before-TP exit check ALWAYS precedes rollover swap, break-even, and trailing-stop updates on bar `k`.
- API contract: exact `snake_case` DTOs and defaults locked in `design.md` Section 6.6 inside `trading_shared.envelope.ok(...)`.

## Review focus

- Intrabar lookahead: bar hitting initial SL and `be_trigger_r` closes at initial SL, never at BE or trailing SL.
- Accounting invariant: `reconcile_backtest_accounting()` passes within `Decimal("0.01")` across swaps, commissions, floored `lot_step`, and skipped orders.
- Two-anchor context truncation: `bars <= 200` total with accurate `entry_bar_index`, `exit_bar_index`, and `anchor_gap_bars`.
- `london_ny_breakout_rr` causality: `signals[:i+1]` invariant to future bars `bars[i+1:]`.

---

### Task 1: `services/strategies` Regime Metadata & `london_ny_breakout_rr` Preset

**Files:**
- Modify: `services/strategies/src/strategies_service/domain/models.py`
- Modify: `services/strategies/src/strategies_service/domain/catalog.py`
- Modify: `services/strategies/src/strategies_service/adapters/inbound/http/schemas.py`
- Test: `services/strategies/tests/unit/test_causality_and_catalog.py`
- Test: `services/strategies/tests/integration/test_strategies_api.py`

**Interfaces:**
- Produces: `StrategyTemplate.market_regime`, `StrategyTemplate.recommended_risk_config`, `london_ny_breakout_rr` preset, updated `TemplateOut`.

- [ ] **Step 1:** Write failing unit/integration tests for `london_ny_breakout_rr` causality (`bars[:i+1]` invariance), validation, and `GET /catalog` regime/risk fields.
- [ ] **Step 2:** Implement `StrategyTemplate` fields, `ema_atr_trend`/`rsi_mean_reversion` metadata, `london_ny_breakout_rr` causal breakout logic, and `TemplateOut.from_domain`.
- [ ] **Step 3:** Run `pytest services/strategies/tests -q -rs` -> PASS.

---

### Task 2: `services/backtester` Domain Models, `SymbolSpec`, `OhlcvIntegrityValidator`

**Files:**
- Modify: `services/backtester/src/backtester_service/domain/models.py`
- Create: `services/backtester/src/backtester_service/domain/integrity.py`
- Test: `services/backtester/tests/unit/test_integrity.py`

**Interfaces:**
- Produces: `SymbolSpec.for_symbol`, `RiskConfig`, `ExecutionGuards`, `ValidationConfig`, `DataIntegrityReport`, `BenchmarkSuite`, `CostSensitivityReport`, `PeriodStabilityReport`, `RepresentativePicks`, `TradeChartContext`, `OhlcvIntegrityValidator`.

- [ ] **Step 1:** Write failing tests for `OhlcvIntegrityValidator` (monotonicity, duplicates, OHLC invariant, non-positive values, `fx_24_5` vs `crypto_24_7` gaps, causal `ffill`, rejecting `bfill`) and `SymbolSpec.for_symbol`.
- [ ] **Step 2:** Implement extended `domain/models.py` and `domain/integrity.py`.
- [ ] **Step 3:** Run unit tests -> PASS.

---

### Task 3: Causal Simulator, Risk Sizing, Swaps, BE/Trail, Accounting Reconciliation, Metrics & Picks

**Files:**
- Modify: `services/backtester/src/backtester_service/domain/simulator.py`
- Modify: `services/backtester/src/backtester_service/domain/reconcile.py`
- Modify: `services/backtester/src/backtester_service/domain/metrics.py`
- Test: `services/backtester/tests/unit/test_simulator_rigor.py`
- Test: `services/backtester/tests/unit/test_reconcile.py`
- Test: `services/backtester/tests/unit/test_risk_metrics.py`

**Interfaces:**
- Produces: `run_causal_simulation` with `RiskConfig`/`ExecutionGuards`/`SymbolSpec`, `reconcile_backtest_accounting` with `swap_usd`, `compute_risk_metrics` (`avg_r`, `expectancy_r`, `sqn`, `total_swap_usd`, `skipped_risk_too_small_count`, `spread_blocked_count`, `exposure_pct`, `turnover_per_30d`), `select_representative_picks`.

- [ ] **Step 1:** Write failing tests for zero intrabar BE/trail lookahead, `lot_step` flooring / `< min_lot` skip, session wrap-around + spread guards, 21:00 UTC + Wednesday 3x swap reconciliation, R-metrics/SQN, and `select_representative_picks`.
- [ ] **Step 2:** Implement updates in `simulator.py`, `reconcile.py`, and `metrics.py`.
- [ ] **Step 3:** Run unit tests -> PASS.

---

### Task 4: Empirical Benchmarks, Cost Sensitivity, Period Stability (DSR) & Lazy Trade Context

**Files:**
- Create: `services/backtester/src/backtester_service/domain/benchmarks.py`
- Create: `services/backtester/src/backtester_service/domain/context.py`
- Test: `services/backtester/tests/unit/test_benchmarks_and_context.py`

**Interfaces:**
- Produces: `SplitMix64`, `compute_benchmark_suite`, `compute_cost_sensitivity`, `compute_period_stability`, `build_trade_chart_context`.

- [ ] **Step 1:** Write failing tests for `SplitMix64` determinism, Buy-and-Hold + `N=200` Monte Carlo P5/median/P95 curves (`<= 500` pts), `0x..3x` cost sweep (`breakeven_friction_multiplier`, base-spread guard preservation), `is_oos_split`/`train_val_test`/`walk_forward` with `embargo_bars` + DSR + Block Bootstrap CI, and `build_trade_chart_context` (`<= 200` bars, two-anchor truncation).
- [ ] **Step 2:** Implement `domain/benchmarks.py` and `domain/context.py`.
- [ ] **Step 3:** Run unit tests -> PASS.

---

### Task 5: Persistence, Use Cases, HTTP Endpoints & Documentation

**Files:**
- Modify: `services/backtester/src/backtester_service/application/ports/repositories.py`
- Modify: `services/backtester/src/backtester_service/application/use_cases/runs.py`
- Modify: `services/backtester/src/backtester_service/adapters/outbound/memory_repositories.py`
- Modify: `services/backtester/src/backtester_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/backtester/src/backtester_service/adapters/inbound/http/schemas.py`
- Modify: `services/backtester/src/backtester_service/adapters/inbound/http/router.py`
- Modify: `services/backtester/src/backtester_service/bootstrap.py`
- Modify: `services/backtester/tests/unit/test_use_cases.py`
- Modify: `services/backtester/tests/integration/test_backtester_api.py`
- Modify: `docs/services-catalog.md`, `docs/CHANGELOG.md`, `specs/README.md`, `specs/010-backtest-rigor-and-trade-inspector/design.md`

- [ ] **Step 1:** Write failing use-case and integration tests for `backtest_trades` / `backtest_benchmarks` Mongo persistence, `GET /benchmarks`, `GET /cost-sensitivity`, `GET /trades/{trade_number}/context`, `404` cross-tenant isolation, and Section 6.6 schema contract.
- [ ] **Step 2:** Implement ports, repositories, use cases, schemas, router, and bootstrap wiring.
- [ ] **Step 3:** Run full suite (`pytest libs/shared/tests services tests -q -rs`) and `ruff check . && ruff format --check .` -> 0 failed, 0 skipped, 0 lint/format errors.
- [ ] **Step 4:** Update `docs/services-catalog.md`, `docs/CHANGELOG.md`, `specs/README.md`, and `specs/010-backtest-rigor-and-trade-inspector/design.md`.
