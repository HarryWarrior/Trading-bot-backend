# 014 — Custom Strategy Builder: Declarative Causal Rule Engine Implementation Plan

**Goal:** Deliver the closed, `eval()`-free Declarative Rule AST (`StrategyDefinition` JSON DSL), 10 pure-Python zero-lookahead causal indicators, 5 Phase 1 starter blueprints, AST validation & promotion-readiness gates, and full execution parity across `strategies`, `backtester` (Spec `010`), and `execution` (Spec `003`).

**Architecture:** `strategies/domain/` owns the typed `StrategyDefinition` AST (`dsl.py`), `StrategyAstValidator`, deterministic `definition_sha256` & `rule_summary_en`/`rule_summary_es`, clean-room causal indicators (`indicators.py`), shared `CausalDslEvaluator` (`dsl_evaluator.py`), and 5 starter blueprints (`blueprints.py`) with zero framework imports. `backtester` and `execution` consume resolved `custom_dsl` snapshots via `StrategyGateway`, execute `CausalSignal` (`exit_long`/`exit_short` with `exit`-before-`entry` bar-open order and zero-ATR guard), and enforce Spec `010` rigor verification (`promotion-readiness`) before activating `paper` or `live` deployments.

**Spec:** `specs/014-strategy-builder/design.md`

## Global constraints

- Hexagonal boundaries: `domain/` and `application/` never import `fastapi`, `starlette`, `motor`, `pymongo`, `pydantic_settings`, or `httpx`.
- Zero `eval()`, `exec()`, `compile()`, `pickle`, `random`, `np.random`, or hard-coded `10000`/`25000` literals under `services/` or `libs/`.
- Complexity & numeric limits: `max_indicators <= 12`, `max_ast_depth <= 6`, `max_ast_nodes <= 64`, `max_lookback_offset <= 50` (`>= 0`), finite `Decimal` constants in `[-1_000_000, 1_000_000]`, `atr_adjustment.multiplier` in `[-5, 5]`.
- Closed-bar causality: single runtime warmup gate `len(visible) >= warmup_bars`; `HigherTimeframeEMA` strictly reads `h.close_time <= bar[k].close_time`; `SessionRangeBox` rejects `session_start_utc == session_end_utc` and `base_timeframe == "D1"`, and sets `is_ready = 0` inside active session or when `box_bars == 0`.
- Multi-tenancy: every query/document scoped by `user_id`; cross-tenant IDs return `404 NOT_FOUND`.
- Promotion gate: `custom_dsl` versions require `paper_ready == true` (matching `definition_sha256`, `DataIntegrityReport.passed`, non-single `validation_mode` with `PeriodStabilityReport`, `BenchmarkSuite`, and `CostSensitivityReport >= 1.5x`) before `paper` or `live` activation in `execution`.

## Review focus

- `HigherTimeframeEMA` partial-bar leak when base `M15` bars advance inside an unclosed `H4` candle.
- `SessionRangeBox` overnight wrap-around (`22..06`) and gap/weekend `box_bars == 0` returning `is_ready = 0` and `None` outputs without crashing predicates.
- `CROSSES_ABOVE` / `CROSSES_BELOW` `+1` warmup applied to both operands and `atr_adjustment` offsets.
- Same-bar `exit`-before-`entry` precedence and `simulator.py` bar-`t`-open `exit_long` / `exit_short` closes (`exit_reason="SIGNAL"`).
- Zero-ATR guard when `sl_mode == "atr_multiple"` and `atr <= 0` (`skipped_risk_too_small_count += 1`).
- Route ordering in `strategies` (`/builder/catalog`, `/builder/validate`, `/internal/*` before `/{strategy_id}`) and fail-closed `PromotionGateBlocked` (`409`) in `execution`.

---

### Task 1: DSL AST, Validator, Warmup & Canonical Hash (`services/strategies`)

**Files:**
- Create: `services/strategies/src/strategies_service/domain/dsl.py`
- Modify: `services/strategies/src/strategies_service/domain/errors.py`
- Test: `services/strategies/tests/unit/test_dsl_validator.py`

**Interfaces:**
- Produces: `StrategyDefinition`, `IndicatorSpec`, `AtrAdjustment`, `PriceFieldOperand`, `IndicatorOutputOperand`, `ConstantOperand`, `RulesBlock`, `ConditionNode` union, `StrategyAstValidator`, `DslValidationIssue`, `DslValidationResult`, `parse_strategy_definition`, `compute_definition_sha256`, `InvalidDslDefinition`.

- [x] **Step 1:** Write failing unit tests in `test_dsl_validator.py` covering valid AST parsing, unknown indicator/op/output/id rejection with exact JSON paths, negative/oversized offsets, depth > 6, nodes > 64, indicators > 12, `htf <= base_timeframe`, `SessionRangeBox` invalid configs (`start == end`, `D1`), `atr_adjustment` bounds/type check, recursive `warmup_bars`, canonical `definition_sha256`, warnings, and deterministic EN/ES summaries.
- [x] **Step 2:** Run `pytest services/strategies/tests/unit/test_dsl_validator.py` → FAIL.
- [x] **Step 3:** Implement `domain/dsl.py` and `InvalidDslDefinition` in `domain/errors.py`.
- [x] **Step 4:** Run tests → PASS. Ruff clean.

---

### Task 2: Pure-Python Zero-Lookahead Indicator Engine (`services/strategies`)

**Files:**
- Create: `services/strategies/src/strategies_service/domain/indicators.py`
- Test: `services/strategies/tests/unit/test_indicators.py`

**Interfaces:**
- Consumes: `IndicatorSpec`, `Bar`, `TIMEFRAME_MINUTES` from `domain/dsl.py` and `domain/models.py`.
- Produces: `compute_indicator_series(spec: IndicatorSpec, bars: list[Bar], base_timeframe: str) -> dict[str, list[float | None]]`.

- [x] **Step 1:** Write failing tests in `test_indicators.py` verifying mathematical accuracy of all 10 indicators (`EMA`, `SMA`, `RSI` including flat-bar `50.0`, `ATR`, `ADX`, `BollingerBands` `ddof=0` & `middle==0` guard, `DonchianChannel`, `MACD`, `SessionRangeBox` active/weekend/wrap-around, `HigherTimeframeEMA` strictly closed HTF bars) and prefix truncation invariance.
- [x] **Step 2:** Run `pytest services/strategies/tests/unit/test_indicators.py` → FAIL.
- [x] **Step 3:** Implement `domain/indicators.py`.
- [x] **Step 4:** Run tests → PASS. Ruff clean.

---

### Task 3: Causal DSL Evaluator & Starter Blueprints (`services/strategies`)

**Files:**
- Modify: `services/strategies/src/strategies_service/domain/models.py`
- Modify: `services/strategies/src/strategies_service/domain/catalog.py`
- Create: `services/strategies/src/strategies_service/domain/dsl_evaluator.py`
- Create: `services/strategies/src/strategies_service/domain/blueprints.py`
- Test: `services/strategies/tests/unit/test_dsl_evaluator_and_blueprints.py`

**Interfaces:**
- Consumes: `StrategyDefinition`, `StrategyAstValidator` (`dsl.py`), `compute_indicator_series` (`indicators.py`).
- Produces: `CausalSignal.exit_long` / `exit_short`, `UserStrategy` / `StrategyVersion` DSL fields, `CausalDslEvaluator` (`signals_for_series`, `on_bar`), `STARTER_BLUEPRINTS`, `BUILDER_INDICATOR_CATALOG`, `BUILDER_OPERATOR_CATALOG`.

- [x] **Step 1:** Write failing tests for `CausalDslEvaluator` (warmup gate `len(visible) >= warmup_bars`, `CROSSES_ABOVE`/`CROSSES_BELOW`, `PRICE_RELATION`, `IN_SESSION_UTC`, `BETWEEN`, `atr_adjustment`, `conflict_policy == "skip"`, `exit`-before-`entry` same-bar precedence, hedging-safe `CLOSE_POSITION`, truncation parity `eval(bars[:k+1]) == eval(full_bars)[:k+1]`) and all 5 Starter Blueprints.
- [x] **Step 2:** Run `pytest services/strategies/tests/unit/test_dsl_evaluator_and_blueprints.py` → FAIL.
- [x] **Step 3:** Extend `models.py`, update `catalog.py` (`signal_to_intents` supporting `exit_long`/`exit_short`), implement `dsl_evaluator.py` and `blueprints.py`.
- [x] **Step 4:** Run tests → PASS. Ruff clean.

---

### Task 4: Strategies Persistence, Gateways, Use Cases & HTTP API (`services/strategies`)

**Files:**
- Create: `services/strategies/src/strategies_service/application/ports/backtester_gateway.py`
- Create: `services/strategies/src/strategies_service/adapters/outbound/http_backtester_gateway.py`
- Create: `services/strategies/src/strategies_service/application/use_cases/get_builder_catalog.py`
- Create: `services/strategies/src/strategies_service/application/use_cases/validate_dsl.py`
- Create: `services/strategies/src/strategies_service/application/use_cases/check_promotion_readiness.py`
- Modify: `services/strategies/src/strategies_service/application/ports/strategy_repository.py`
- Modify: `services/strategies/src/strategies_service/application/use_cases/create_strategy.py`
- Modify: `services/strategies/src/strategies_service/application/use_cases/add_version.py`
- Modify: `services/strategies/src/strategies_service/application/use_cases/evaluate_version.py`
- Modify: `services/strategies/src/strategies_service/adapters/outbound/memory_strategy_repository.py`
- Modify: `services/strategies/src/strategies_service/adapters/outbound/mongo_strategy_repository.py`
- Modify: `services/strategies/src/strategies_service/adapters/inbound/http/schemas.py`
- Modify: `services/strategies/src/strategies_service/adapters/inbound/http/router.py`
- Modify: `services/strategies/src/strategies_service/settings.py`
- Modify: `services/strategies/src/strategies_service/bootstrap.py`
- Modify: `services/strategies/src/strategies_service/main.py`
- Test: `services/strategies/tests/unit/test_use_cases.py`
- Test: `services/strategies/tests/integration/test_strategies_api.py`

**Interfaces:**
- Produces: `GET /builder/catalog`, `POST /builder/validate`, backward-compatible `POST /` & `POST /{id}/versions` for `kind="custom_dsl"`, `POST /{id}/versions/{vid}/promotion-readiness`, `GET /internal/promotion-readiness`, audit events (`create_strategy`, `create_version`, `promotion_readiness`), Mongo indexes `(user_id, kind, updated_at desc)` and `(user_id, definition_sha256)`.

- [x] **Step 1:** Write failing unit and integration tests for `GetBuilderCatalog`, `ValidateDsl`, `CreateStrategy`/`AddStrategyVersion`/`EvaluateVersion` (`custom_dsl`), `CheckPromotionReadiness`, `422` structured AST error responses, `404` cross-tenant isolation, and MongoDB persistence.
- [x] **Step 2:** Run tests → FAIL.
- [x] **Step 3:** Implement ports, repositories, use cases, gateways, schemas, router, settings, and bootstrap wiring.
- [x] **Step 4:** Run `pytest services/strategies/tests -q -rs` → PASS. Ruff clean.

---

### Task 5: Backtester Parity & Internal Rigor Query (`services/backtester`)

**Files:**
- Modify: `services/backtester/src/backtester_service/domain/models.py`
- Modify: `services/backtester/src/backtester_service/domain/simulator.py`
- Modify: `services/backtester/src/backtester_service/application/ports/repositories.py`
- Modify: `services/backtester/src/backtester_service/application/use_cases/runs.py`
- Modify: `services/backtester/src/backtester_service/adapters/outbound/http_gateways.py`
- Modify: `services/backtester/src/backtester_service/adapters/outbound/memory_repositories.py`
- Modify: `services/backtester/src/backtester_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/backtester/src/backtester_service/adapters/inbound/http/schemas.py`
- Modify: `services/backtester/src/backtester_service/adapters/inbound/http/router.py`
- Modify: `services/backtester/src/backtester_service/bootstrap.py`
- Test: `services/backtester/tests/unit/test_simulator_causality.py`
- Test: `services/backtester/tests/unit/test_use_cases.py`
- Test: `services/backtester/tests/integration/test_backtester_api.py`

**Interfaces:**
- Produces: `CausalSignal.exit_long` / `exit_short`, `BacktestRun.strategy_kind` / `definition_sha256`, `GetRigorRunForVersion`, `GET /api/v1/backtester/internal/runs/rigor` (service-key protected).

- [x] **Step 1:** Write failing tests for bar-`t`-open `exit_long`/`exit_short` closes (`exit_reason="SIGNAL"`), zero-ATR `skipped_risk_too_small_count` guard, `risk_config`/`execution_guards` hydration from resolved version, and `/internal/runs/rigor`.
- [x] **Step 2:** Run tests → FAIL.
- [x] **Step 3:** Implement changes across `models.py`, `simulator.py`, `runs.py`, repositories, gateways, schemas, router, and bootstrap.
- [x] **Step 4:** Run `pytest services/backtester/tests -q -rs` → PASS. Ruff clean.

---

### Task 6: Execution Promotion Gate & Custom DSL Parity (`services/execution`)

**Files:**
- Modify: `services/execution/src/execution_service/domain/deployment.py`
- Modify: `services/execution/src/execution_service/domain/errors.py`
- Modify: `services/execution/src/execution_service/application/ports/execution_ports.py`
- Modify: `services/execution/src/execution_service/application/use_cases/coordinator.py`
- Modify: `services/execution/src/execution_service/adapters/outbound/http_gateways.py`
- Modify: `services/execution/src/execution_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/execution/src/execution_service/adapters/inbound/http/schemas.py`
- Modify: `services/execution/src/execution_service/bootstrap.py`
- Test: `services/execution/tests/unit/test_use_cases.py`
- Test: `services/execution/tests/integration/test_execution_api.py`

**Interfaces:**
- Produces: `Deployment.strategy_kind` / `definition_sha256`, `PromotionGateBlocked` (`409 PROMOTION_GATE_BLOCKED`), `StrategyGateway.check_promotion_readiness`.

- [x] **Step 1:** Write failing tests verifying `StartPaper` and `PromoteToLive` block `custom_dsl` deployments with `PromotionGateBlocked` (`409`) when `paper_ready == False`, and allow promotion when `paper_ready == True` + Spec `003` gates pass.
- [x] **Step 2:** Run tests → FAIL.
- [x] **Step 3:** Implement domain, port, gateway, use case, repository, schema, and bootstrap updates.
- [x] **Step 4:** Run `pytest services/execution/tests -q -rs` → PASS. Ruff clean.

---

### Task 7: Cross-Service Acceptance Suite, Docs & Full Verification

**Files:**
- Modify: `tests/acceptance_services/harness.py`
- Create: `tests/acceptance_services/test_custom_strategy_builder_flow.py`
- Modify: `docs/CHANGELOG.md`
- Modify: `docs/services-catalog.md`
- Modify: `services/strategies/README.md`
- Modify: `services/backtester/README.md`

- [x] **Step 1:** Wire `HttpBacktesterGateway` (via `_LazyAppTransport`) and `HttpAuditRecorder` into `strategies_app` inside `tests/acceptance_services/harness.py`.
- [x] **Step 2:** Write `tests/acceptance_services/test_custom_strategy_builder_flow.py` exercising all 5 starter blueprints, zero-lookahead HTF & SessionRangeBox, truncation parity, Spec `010` rigor backtest (`is_oos_split` + `BenchmarkSuite` + `CostSensitivity`), promotion-readiness block/pass, `execution` paper/live parity, and multi-tenant `404` isolation.
- [x] **Step 3:** Update `docs/CHANGELOG.md`, `docs/services-catalog.md`, `services/strategies/README.md`, `services/backtester/README.md`.
- [x] **Step 4:** Run full test suite (`pytest libs/shared/tests services tests -q -rs`) and `ruff check . && ruff format --check .` → 0 failures, 0 skipped.

## Rulings

- `Task 4`: Existing `MongoStrategyRepository` uses collection `db["strategies"]` and `db["strategy_versions"]`; kept collection names unchanged for backward compatibility with Spec `003`/`010` data and tests.
