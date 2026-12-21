# 018 — Hardened Real-Money Live Execution, Cross-Account Promotion & Immutable Legal Risk Disclaimer Plan

**Goal:** Close Spec `016` Phase 2 so real-money `LIVE` execution shares 100% Spec `010`/`016` parity with `BROKER_DEMO` via `step_managed_broker`, supports cross-account Demo → Real promotion with lineage, enforces an 8-check live preflight + immutable versioned EN/ES legal risk disclaimer, settles real PnL/R from `journal`, and fails closed with `No-Auto-Resume`.
**Architecture:** Pure Python domain modules (`domain/disclaimer.py`, `domain/preflight.py`) stay framework-free; `journal` exposes a service-key lookup endpoint consumed by `JournalHttpGateway`; `demo_step.py` generalizes into `step_managed_broker` shared by `BROKER_DEMO` and `LIVE`; `ExecutionRunnerLoop` enforces `No-Auto-Resume` and `magic`-scoped `HALT`.
**Spec:** `specs/018-live-real-money-execution-and-disclaimer/design.md`

## Global constraints

- Hexagonal boundaries: `domain/` (`stdlib` + `Decimal` + `hashlib` only; zero Motor/FastAPI/httpx imports).
- Multi-tenancy: cross-tenant lookups return `404`; `discovery_sandbox` JWTs return `403`.
- Real data only: real `journal` trade settlement for `net_pnl_usd`/`r_multiple`; zero simulated or placeholder data.
- Spec `003` backward compatibility: `promote-live` with `expected_trade_mode="demo"` works identically when `target_account_ref`, `target_broker_symbol`, and `disclaimer_acceptance` are omitted.
- Fail-closed `LIVE`: never auto-resume `LIVE_RUNNING` after any breach; always require explicit `POST /resume-live`.

## Review focus

- Exact deterministic `sha256` verification and `400 RISK_DISCLAIMER_REQUIRED` / `409 DISCLAIMER_VERSION_MISMATCH` handling.
- Exact 8-check keys in `evaluate_live_preflight` with fail-closed `demo_gate_and_parity_passed` (`baseline is not None`, `sufficient_sample` using `dep.min_paper_trades`, `orders_queued > 0`, `status != "high_drift"`), `unpriced_closures_count` on `ParityDriftReport`, and server-side enforcement on `promote-live` (`409 LIVE_PREFLIGHT_FAILED`).
- Idempotent `pending_settlement` retention & dedupe by `position_ticket`, `r_multiple` strictly from entry `initial_sl` snapshot (`None` if missing/`<= 0`), UTC `date()` daily resets / `close_time` attribution, and `consecutive_losses` reset only on `net_pnl_usd > 0`.
- Fail-close non-USD `tick_value` (`SKIPPED_INVALID` when `tick_value is None or <= 0` in `LIVE`), forbid `allow_min_lot_floor_override` on `real`, active `Mandate` sizing & `evaluate_order_guard`.
- Account-level multi-deployment exposure (`d.mode == dep.mode`, in-flight `OPEN_MARKET` `pending_commands` in `combined_open`), sibling `LIVE` pause + `requires_manual_resume=True` on `arm_account(False)`, strict `no-auto-resume` (`auto_pause_on_breach=True`), `R2` full state reset + `source_demo_account_ref != target_account_ref` + `magic_number` uniqueness, and `MODIFY_SL_TP` `ACKED_DONE` discipline.

---

### Task 1: Pure Domain Disclaimer, 8-Check Live Preflight & Errors

**Files:**
- Create: `services/execution/src/execution_service/domain/disclaimer.py`
- Modify: `services/execution/src/execution_service/domain/preflight.py`
- Modify: `services/execution/src/execution_service/domain/errors.py`
- Modify: `services/execution/src/execution_service/domain/deployment.py`
- Test: `services/execution/tests/unit/test_disclaimer_and_live_preflight.py`

**Interfaces:**
- Produces: `LIVE_RISK_DISCLAIMER_VERSION = "2026-12-v1"`, `REQUIRED_DISCLAIMER_CLAUSE_KEYS`, `get_canonical_live_disclaimer()`, `validate_disclaimer_acceptance()`, `DisclaimerAcceptance`, `evaluate_live_preflight()` (8 exact check keys), `RiskDisclaimerRequired` (`400`), `DisclaimerVersionMismatch` (`409`), `LivePreflightFailed` (`409`), additive `Deployment` fields (`source_demo_account_ref`, `requires_manual_resume`, `live_disclaimer_version`, `live_disclaimer_accepted_at`, `live_max_consecutive_losses`).

- [ ] **Step 1:** Write failing unit tests asserting canonical disclaimer EN/ES content, deterministic `sha256`, all 4 clause keys, rejection of missing/incomplete acceptance (`RISK_DISCLAIMER_REQUIRED`) and stale version/hash (`DISCLAIMER_VERSION_MISMATCH`), `LIVE {target_account_ref}` trimmed case-insensitive match, all 8 `evaluate_live_preflight` checks (including fail-closed `demo_gate_and_parity_passed`: `baseline is not None`, `sufficient_sample` with `min_sample_trades=dep.min_paper_trades`, `orders_queued > 0`, `status != "high_drift"`, rejecting `allow_min_lot_floor_override=True` on `real`), and `unpriced_closures_count` on `ParityDriftReport`.
- [ ] **Step 2:** Run `pytest services/execution/tests/unit/test_disclaimer_and_live_preflight.py -v` → FAIL.
- [ ] **Step 3:** Implement `domain/disclaimer.py`, `evaluate_live_preflight` in `domain/preflight.py` (plus `unpriced_closures_count` in `domain/parity.py`), new error classes in `domain/errors.py`, and additive fields (`pending_settlements`, `settled_position_tickets`, lineage/disclaimer/resume fields) on `Deployment`.
- [ ] **Step 4:** Run unit tests → PASS; `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-018): add canonical live risk disclaimer, 8-check live preflight, and domain errors`.

---

### Task 2: `journal` Internal Trade Lookup, `JournalHttpGateway` & Real PnL/R Settlement

**Files:**
- Modify: `services/journal/src/journal_service/application/ports/repositories.py`
- Modify: `services/journal/src/journal_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/journal/src/journal_service/adapters/inbound/http/router.py`
- Modify: `services/execution/src/execution_service/application/ports/execution_ports.py`
- Modify: `services/execution/src/execution_service/adapters/outbound/http_gateways.py`
- Modify: `services/execution/src/execution_service/application/use_cases/coordinator.py` (`ReconcileDeployment`)
- Test: `services/journal/tests/integration/test_internal_trade_by_position.py`
- Test: `services/execution/tests/unit/test_reconcile_real_pnl.py`

**Interfaces:**
- Produces: `GET /api/v1/journal/internal/trades/by-position?user_id=&account_ref=&position_id=` (`X-Service-Key`, `200 { trade: TradeOut }` / `404`), `JournalGateway` port + `JournalHttpGateway` adapter.

- [ ] **Step 1:** Write failing tests verifying `X-Service-Key` enforcement (`403` invalid/missing), `404` on cross-tenant/missing position, idempotent `pending_settlement` snapshot retention until `journal` returns the `source="mt5"` closed trade keyed by `position_id`, dedupe by `position_ticket`, `r_multiple = net_pnl_usd / initial_risk_usd` strictly from entry `initial_sl` snapshot (`None` if missing/`<= 0`), UTC `date()` daily reset & `close_time` loss attribution, `consecutive_losses` reset only when `net_pnl_usd > 0`, and `unpriced_closures_count` on `ParityDriftReport`.
- [ ] **Step 2:** Run targeted `pytest` suites → FAIL.
- [ ] **Step 3:** Implement `journal` repository lookup + internal router endpoint, `JournalGateway` + `JournalHttpGateway`, and idempotent `ReconcileDeployment` settlement wiring (retaining `pending_settlement` cleanly on `404`).
- [ ] **Step 4:** Run tests → PASS; `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-018): add journal internal trade lookup and real PnL/R settlement in reconcile`.

---

### Task 3: `step_managed_broker`, `ExecutionRunnerLoop` `No-Auto-Resume` & `magic`-Scoped `HALT`

**Files:**
- Modify: `services/execution/src/execution_service/application/use_cases/demo_step.py` (generalize into `step_managed_broker`, keeping `step_broker_demo` wrapper)
- Modify: `services/execution/src/execution_service/application/use_cases/runner.py`
- Modify: `services/execution/src/execution_service/application/use_cases/coordinator.py` (`StepDeployment`, `TriggerKillSwitch`)
- Test: `services/execution/tests/unit/test_step_managed_broker_live.py`
- Test: `services/execution/tests/unit/test_runner_live_no_auto_resume.py`

**Interfaces:**
- Consumes: Task 1/2 domain & `JournalGateway`
- Produces: `step_managed_broker` shared by `BROKER_DEMO` and `LIVE`, `Mandate` enforcement during `LIVE` ticks, `magic`-scoped `HALT`/`FLATTEN_ALL`, `No-Auto-Resume` pause/halt + conditional account disarm + `Spec 009` audit events (`execution.live_circuit_breaker_paused`, `execution.live_mode_violation`).

- [ ] **Step 1:** Write failing unit tests covering: `LIVE` closed-bar dedup, dynamic `RiskConfig` `Decimal` sizing failing closed (`SKIPPED_INVALID`) when `quote.tick_value is None or quote.tick_value <= 0` (no `tick_size * contract_size` fallback), active `Mandate` sizing & `evaluate_order_guard`, `ExecutionGuards`, continuous monotonic BE/ATR/R trailing `MODIFY_SL_TP` committing `current_sl`/`be_triggered` ONLY on `ACKED_DONE` (tracking only `last_modify_command_id` while `PENDING`), weekend skip, `strict_magic=True`, `magic`-scoped `HALT`/`FLATTEN_ALL`, account-level multi-deployment exposure (`d.mode == dep.mode`, in-flight `OPEN_MARKET` `pending_commands` in `combined_open`, combined `max_open_positions`/`max_daily_loss_usd`), unconditional `auto_pause_on_breach=True` for `LIVE`, `MandateExpired`/breach/`AccountModeMismatch`/`BookMismatch`/`BrokerAmbiguousTimeout`/runner `DomainError`/unhandled exception setting `requires_manual_resume=True`, `arm_account(False)` auditing & pausing sibling `LIVE` deployments on that `account_ref` with `requires_manual_resume=True`, and runner/`CircuitBreaker`/`ReconcileDeployment` never auto-resuming `LIVE`.
- [ ] **Step 2:** Run unit tests → FAIL.
- [ ] **Step 3:** Implement `step_managed_broker`, `ACKED_DONE`-only SL/BE commits, account-level exposure guards, runner `No-Auto-Resume` + sibling pause on `arm_account(False)`, and `magic`-scoped `HALT` handling.
- [ ] **Step 4:** Run tests → PASS; `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-018): unify managed broker execution for LIVE with no-auto-resume and magic-scoped HALT`.

---

### Task 4: Use Cases, Mongo `disclaimer_acceptances`, HTTP Routes & Audit Events

**Files:**
- Modify: `services/execution/src/execution_service/application/ports/execution_ports.py`
- Modify: `services/execution/src/execution_service/adapters/outbound/mongo_repositories.py`
- Modify: `services/execution/src/execution_service/application/use_cases/coordinator.py` (or dedicated `live_promotion.py` re-exported from `coordinator.py`)
- Modify: `services/execution/src/execution_service/adapters/inbound/http/schemas.py`
- Modify: `services/execution/src/execution_service/adapters/inbound/http/router.py`
- Modify: `services/execution/src/execution_service/bootstrap.py`
- Test: `services/execution/tests/integration/test_execution_api_live.py`

**Interfaces:**
- Produces:
  - `GET /api/v1/execution/live-disclaimer`
  - `GET /api/v1/execution/deployments/{id}/live-preflight?target_account_ref=&target_broker_symbol=`
  - `POST /api/v1/execution/deployments/{id}/promote-live` (Spec `003` backward-compatible + optional cross-account & disclaimer fields)
  - `POST /api/v1/execution/deployments/{id}/resume-live`
  - Additive `DeploymentOut` fields (`source_demo_account_ref`, `requires_manual_resume`, `live_disclaimer_version`, `live_disclaimer_accepted_at`, `live_max_consecutive_losses`)
  - MongoDB `disclaimer_acceptances` collection (immutable insert-only, indexed by `(user_id, deployment_id, accepted_at)`)

- [ ] **Step 1:** Write failing integration tests verifying all 4 endpoints, exact `ok(...)` response shapes, Spec `003` `expected_trade_mode="demo"` backward compatibility, cross-account Demo → Real promotion clearing `open_positions`/`position_states`/`pending_commands`/`pending_settlements`, resetting `daily_realized_loss_usd=0.00`/`consecutive_losses=0`/`circuit_breaker`, asserting `source_demo_account_ref != target_account_ref`, verifying `magic_number` uniqueness across `LIVE` deployments on `target_account_ref`, rejecting/forcing `allow_min_lot_floor_override=False` on `real`, immutable `DisclaimerAcceptance` persistence + `execution.live_disclaimer_accepted` audit, `400 RISK_DISCLAIMER_REQUIRED`, `409 DISCLAIMER_VERSION_MISMATCH`, `409 LIVE_PREFLIGHT_FAILED`, `404` cross-tenant, and `403` sandbox denial.
- [ ] **Step 2:** Run `pytest services/execution/tests/integration/test_execution_api_live.py -v` → FAIL.
- [ ] **Step 3:** Implement `GetLiveDisclaimer`, `GetLivePreflight`, updated `PromoteToLive`, `ResumeLiveDeployment`, `disclaimer_acceptances` persistence, HTTP schemas/routes, and DI wiring in `bootstrap.py`.
- [ ] **Step 4:** Run tests → PASS; `ruff check` and `ruff format --check` clean.
- [ ] **Step 5:** Commit `feat(spec-018): expose live disclaimer, 8-check preflight, cross-account promote-live, and resume-live APIs`.

---

### Task 5: End-to-End Acceptance Suite, Full Verification & Changelog

**Files:**
- Create: `tests/acceptance_services/test_spec018_live_real_money_pipeline.py`
- Modify: `tests/acceptance_services/harness.py` (wire `JournalHttpGateway` if needed)
- Modify: `docs/CHANGELOG.md` (via `python scripts/update_changelog.py`)

- [ ] **Step 1:** Write cross-service acceptance tests verifying: full `BROKER_DEMO` → 8-check `live-preflight` → `GET /live-disclaimer` → cross-account `promote-live` (`demo` account → `real` account with broker symbol alias) → autonomous `LIVE` entry + BE/trailing `MODIFY_SL_TP` → real `journal` SL/TP settlement (`net_pnl_usd`, `r_multiple`) → circuit-breaker breach setting `requires_manual_resume=True` (runner does NOT auto-resume) → explicit `POST /resume-live` → plus `400`/`409`/`404`/`403` negative paths and Spec `003` demo-target compatibility.
- [ ] **Step 2:** Run `pytest tests/acceptance_services/test_spec018_live_real_money_pipeline.py -v` and fix any integration glue.
- [ ] **Step 3:** Run full verification: `pytest libs/shared/tests services tests -q -rs`, `ruff check .`, `ruff format --check .`, and `python scripts/update_changelog.py`.
- [ ] **Step 4:** Mark `specs/018-live-real-money-execution-and-disclaimer/design.md` and `specs/README.md` as `done` upon QA Go.
