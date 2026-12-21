# 018 — Hardened Real-Money Live Execution, Cross-Account Promotion & Immutable Legal Risk Disclaimer (design) *(Spec 016 Phase 2)*

- **Status:** approved
- **Date:** 2026-12-21
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/018-live-real-money-execution-ui/design.md`
- **Services touched:** `execution` (`8008`), `journal` (`8002`), `mt5-bridge` (`8005` + `ea/TradingJournalBridge.mq5` v2.1), `strategies` (`8006`), `audit` (`8010`)
- **Depends on:** [002](../002-mt5-ea-bridge-sync/design.md) (`mt5-bridge` EA), [003](../003-strategy-backtest-live/design.md) (`Mandate`, `promote-live`, `HALT`), [009](../009-observability-and-audit-trail/design.md) (`audit_events`, `X-Request-ID`), [010](../010-backtest-rigor-and-trade-inspector/design.md) (`RiskConfig`, `ExecutionGuards`, BE/ATR/R trailing), [011](../011-contextual-help-and-tutorials/design.md) (glossary topics), [014](../014-strategy-builder/design.md) (`promotion-readiness`), [016](../016-broker-demo-execution-and-parity/design.md) (`BROKER_DEMO`, `ExecutionRunnerLoop`, `demo_step.py`, `ParityDriftReport`, EA v2.1 dual locks)

## 1. Intent

Spec `016` delivered an autonomous, strategy-agnostic **MT5 Broker-Demo** pipeline with full Spec `010` risk, guard, and exit parity (`sizing.py`, `position_manager.py`, `ExecutionRunnerLoop`, `ParityDriftReport`, EA v2.1 `AllowRealAccountExecution=false`). However, auditing the **Demo → Live Real-Money** transition exposes four critical production safety gaps:

1. **`LIVE` lacks Spec `010` execution parity:** `demo_step.py` only serves `BROKER_DEMO`; `LIVE_RUNNING` deployments fall back to the legacy manual `/step` path without autonomous closed-bar deduplication, pre-step auto-reconcile, dynamic `Decimal` `tick_value` sizing, `ExecutionGuards`, continuous monotonic BE/ATR/R trailing, weekend skipping, or `magic`-scoped `HALT`/`FLATTEN_ALL`.
2. **No cross-account Demo → Real promotion:** Real capital lives on a separate MT5 account (`trade_mode == "real"`) with potentially different broker symbol suffixes (e.g., `GOLD` → `GOLD.pro`). `promote-live` cannot re-target `account_ref`/`broker_symbol` while preserving audit lineage (`source_demo_account_ref`) and clearing stale demo positions.
3. **No immutable legal risk disclaimer:** Promoting to a `trade_mode == "real"` account only requires a text `consent_phrase`—there is no canonical, versioned, hash-verified legal risk disclaimer covering capital loss, algorithmic risk, slippage/connectivity, and manual supervision with durable immutable acceptance evidence.
4. **Incomplete live preflight, estimated PnL settlement, and unsafe auto-resume semantics:** There is no 8-check live preflight gate verifying `trade_mode == "real"` and `ea_real_execution_unlocked`; `ReconcileDeployment` cannot look up real broker-settled `net_pnl_usd`/`r_multiple` from `journal` when SL/TP closes a trade; and `LIVE_RUNNING` breaches must strictly require explicit manual resumption (`No-Auto-Resume`).

This spec closes Spec `016` Phase 2 so real-money execution matches every Spec `010` and `016` invariant, requires cross-account preflight + immutable legal disclaimer consent, settles real PnL from `journal`, and fails closed with `No-Auto-Resume`.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Unified Spec `010` Parity in `LIVE` (`R1`):** Generalize `demo_step.py` into `step_managed_broker` shared by `BROKER_DEMO` and `LIVE` with identical closed-bar dedup, auto-reconcile, dynamic `RiskConfig` sizing (`Decimal`), `ExecutionGuards`, continuous monotonic BE/ATR/R trailing, timeframe-aware staleness + weekend skip, `strict_magic=True`, `magic`-scoped `HALT`/`FLATTEN_ALL`, and `Mandate` enforcement.
- **Cross-Account Demo → Real Promotion (`R2`):** Allow `POST /promote-live` to accept optional `target_account_ref` and `target_broker_symbol` (defaulting to current values for 100% Spec `003` backward compatibility), preserve `source_demo_account_ref` for lineage, clear demo position state, and retain deterministic `magic_number`.
- **Immutable Versioned Legal Risk Disclaimer (`R3`):** Serve canonical bilingual disclaimer (`LIVE_RISK_DISCLAIMER_VERSION = "2026-12-v1"`, deterministic `sha256`, 4 required clauses) via `GET /live-disclaimer`, enforce acceptance + `consent_phrase = "LIVE {target_account_ref}"` on `promote-live` when `expected_trade_mode == "real"`, persist immutable `DisclaimerAcceptance`, and emit `execution.live_disclaimer_accepted`.
- **8-Check Live Preflight, Real Journal PnL Settlement & `No-Auto-Resume` (`R4`):** Enforce 8 server-side live preflight checks (`409 LIVE_PREFLIGHT_FAILED`), add service-key-guarded `journal` lookup by `(user_id, account_ref, position_id)` for exact broker-settled `net_pnl_usd`/`r_multiple`, and pause/halt any breached `LIVE_RUNNING` deployment with `requires_manual_resume = True` (never auto-resumed by `ExecutionRunnerLoop`).

**Non-goals**
- Changing `BROKER_DEMO` behavior or weakening `D1` (`sim_paper` trades never count toward `LIVE` promotion).
- Automatically unlocking `AllowRealAccountExecution` inside `TradingJournalBridge.mq5` (the trader must deliberately toggle it on their terminal).
- Adding non-MT5 brokers, multi-signature institutional approvals, or automated capital allocation across accounts.
- Giving legal advice beyond presenting and cryptographically recording acceptance of the platform's canonical risk disclosure.

**Anti-goals**
- Using simulated, hardcoded, or estimated PnL when real `journal` trade data is queried for `ReconcileDeployment`.
- Allowing `ExecutionRunnerLoop` to auto-resume a `LIVE_RUNNING` deployment after any loss breach, mandate expiry, mode mismatch, book mismatch, or exception.
- Allowing a missing, incomplete, or stale-hash disclaimer on `promote-live` with `expected_trade_mode == "real"`.
- Breaking Spec `003` callers passing `expected_trade_mode="demo"` without `target_account_ref` or `disclaimer_acceptance`.
- Hardcoding strategy keys, symbols, timeframes, or exit multipliers inside `execution` or `journal`.
- Storing broker passwords anywhere in the platform.

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `adapters -> application -> domain`. `domain/disclaimer.py` and `domain/preflight.py` stay pure Python (`stdlib` + `Decimal` + `hashlib` only; zero FastAPI/Motor/httpx imports).
- **Strict multi-tenancy (`.agents/rules/security.md`):** Every deployment, preflight report, disclaimer acceptance, and internal journal lookup is scoped by `user_id`; cross-tenant IDs return `404 NOT_FOUND`. `discovery_sandbox` JWTs (`Spec 015`) remain rejected with `403 SANDBOX_EXECUTION_FORBIDDEN`.
- **Real data only:** PnL, `r_multiple`, quotes, balances, and trade mode come exclusively from `mt5-bridge` / `journal`; zero placeholder or random data.
- **No stored broker passwords:** EA authenticates via ingest token; backend never stores MT5 passwords.
- **English-only code/docs/API messages:** User-facing disclaimer copy provides canonical `en` and `es` fields inside the disclaimer DTO, while all code, identifiers, logs, error codes, and error messages stay in English.
- **License safety:** Pure `stdlib` / existing SaaS-safe dependencies (`MIT`, `Apache-2.0`, `BSD`); no `GPL`/`AGPL`/`Commons Clause` packages.
- **API contracts (`.agents/rules/api-contracts.md`):** `trading_shared` `ok(...)` / `AppError` envelopes, `snake_case` JSON, UTC ISO-8601 `Z`.
- **Audit trail (`Spec 009`):** Record `execution.live_disclaimer_accepted`, `execution.live_circuit_breaker_paused`, and `execution.live_mode_violation` in `audit` (`8010`).

## 4. Research (Gap Audit vs. Spec `016` Phase 1)

| Component | State after Spec `016` | Phase 2 Gap for Real Money | Spec `018` Upgrade | Verdict |
|---|---|---|---|---|
| `demo_step.py` | Only executes `BROKER_DEMO` with Spec `010` parity | `LIVE_RUNNING` misses runner parity, `strict_magic=True`, and `Mandate` enforcement in the loop | Generalize to `step_managed_broker` shared by `BROKER_DEMO` and `LIVE` | **Adopted** |
| `PromoteToLive` | Keeps same `account_ref` / `broker_symbol`, no disclaimer | Cannot promote Demo → separate Real account or record immutable legal acceptance | Optional `target_account_ref`/`target_broker_symbol`, `source_demo_account_ref` lineage, immutable `DisclaimerAcceptance` | **Adopted** |
| `PreflightReport` | 7 checks locked to `trade_mode == "demo"` | No live preflight verifying `trade_mode == "real"` and `ea_real_execution_unlocked` | 8-check `evaluate_live_preflight` enforced on `promote-live` for `expected_trade_mode == "real"` | **Adopted** |
| `ReconcileDeployment` | Clears closed positions without querying `journal` | Loss counters / `ParityDriftReport` miss real broker SL/TP PnL & `r_multiple` | Service-key `GET /api/v1/journal/internal/trades/by-position` + `JournalHttpGateway` | **Adopted** |
| `ExecutionRunnerLoop` | Pauses `broker_demo` breaches | `LIVE_RUNNING` lacks strict `requires_manual_resume`, account disarm, and `/resume-live` | Fail-closed `No-Auto-Resume` + `POST /resume-live` | **Adopted** |

## 5. Approaches

1. **Generalize `demo_step.py` → `step_managed_broker` + Immutable Disclaimer Collection + Internal Journal Lookup (Chosen):**
   - *Pros:* Guarantees 100% behavioral parity between validated `BROKER_DEMO` runs and `LIVE_RUNNING` capital; keeps Spec `003` `expected_trade_mode="demo"` backward-compatible; produces immutable audit-grade disclaimer evidence; reuses `journal`'s existing real deal settlement pipeline without duplicating fee/swap/commission math.
   - *Cons:* Adds one internal service-key HTTP hop (`execution -> journal`) during reconciliation when a position disappears.
2. **Fork a Separate `live_step.py` Engine:**
   - *Pros:* Decouples demo from live edits.
   - *Cons:* Inevitably drifts from `BROKER_DEMO` parity and doubles risk/sizing/BE/trailing test surface. *Rejected.*
3. **Store Disclaimer Acceptance Only as a Boolean on `Deployment`:**
   - *Pros:* Minimal schema change.
   - *Cons:* Loses immutable historical evidence of exact disclaimer version, SHA-256 hash, timestamp, accepted clauses, and acknowledged account reference. *Rejected.*

## 6. Design & Exact Contracts

### 6.1 Locked Fail-Closed Decisions (`R1–R4`, approved by owner 2026-12-21)

- **R1 — Unified Spec `010` Parity in `LIVE`:** Generalize `demo_step.py` into `step_managed_broker` shared by `BROKER_DEMO` and `LIVE`: closed-bar deduplication (`last_evaluated_bar_time`), pre-step auto-reconcile in `ExecutionRunnerLoop`, dynamic `RiskConfig` sizing (`fixed_lots | risk_pct_equity | risk_usd_fixed` with `Decimal` & `tick_value`), `ExecutionGuards`, continuous monotonic BE + `atr`/`r_multiple` trailing `MODIFY_SL_TP`, timeframe-aware staleness + weekend skip, `strict_magic=True`, `magic`-scoped `HALT`/`FLATTEN_ALL`, and `Mandate` enforcement.
- **R2 — Cross-Account Demo→Real Promotion:** `POST /api/v1/execution/deployments/{id}/promote-live` accepts optional `target_account_ref` and `target_broker_symbol` (defaults to current `account_ref`/`broker_symbol` for 100% Spec `003` `expected_trade_mode="demo"` backward compatibility). Preserves `source_demo_account_ref` on `Deployment` for audit lineage, clears `open_positions`/`position_states`/`pending_commands`/`pending_settlements`, resets `daily_realized_loss_usd=0.00`, `consecutive_losses=0`, and `circuit_breaker`, keeps deterministic `magic_number`, and verifies `source_demo_account_ref != target_account_ref` plus `magic_number` uniqueness across `LIVE` deployments on `target_account_ref` when `expected_trade_mode == "real"`.
- **R3 — Immutable Versioned Legal Risk Disclaimer for `expected_trade_mode == "real"`:** Canonical versioned disclaimer in `domain/disclaimer.py` (`LIVE_RISK_DISCLAIMER_VERSION = "2026-12-v1"`, EN/ES text, deterministic `sha256`, 4 required clauses: `capital_loss_risk`, `algorithmic_execution_risk`, `broker_slippage_connectivity_risk`, `manual_supervision_responsibility`). Exposed via `GET /api/v1/execution/live-disclaimer`. Required on `POST /promote-live` whenever `expected_trade_mode == "real"`, alongside manual `consent_phrase` matching `LIVE {target_account_ref}` (case-insensitive trimmed). Persists immutable `DisclaimerAcceptance` in `disclaimer_acceptances` collection and emits `execution.live_disclaimer_accepted` (`Spec 009` audit). Rejects missing/incomplete with `400 RISK_DISCLAIMER_REQUIRED` or stale version/hash with `409 DISCLAIMER_VERSION_MISMATCH`.
- **R4 — 8-Check Live Preflight, Real Journal PnL Settlement & `No-Auto-Resume`:**
  - `GET /api/v1/execution/deployments/{id}/live-preflight?target_account_ref=...&target_broker_symbol=...` returns 8 checks (exact keys: `ea_heartbeat_fresh`, `trade_mode_is_real`, `ea_real_execution_unlocked`, `broker_symbol_verified`, `warmup_bars_ready`, `promotion_readiness_passed`, `demo_gate_and_parity_passed`, `kill_switch_clear`). Enforced server-side on `promote-live` when `expected_trade_mode == "real"` (`409 LIVE_PREFLIGHT_FAILED`).
  - `journal` adds service-key-guarded `GET /api/v1/journal/internal/trades/by-position?user_id=...&account_ref=...&position_id=...` (`X-Service-Key`, `404` cross-tenant) so `execution` `ReconcileDeployment` settles broker SL/TP closures with real `net_pnl_usd` and `r_multiple`, accurately updating `daily_realized_loss_usd`, `consecutive_losses`, and `ParityDriftReport`.
  - `No-Auto-Resume`: Any `LIVE_RUNNING` breach (`daily_realized_loss_usd >= max_daily_loss_usd`, `consecutive_losses >= max_consecutive_losses`, `MandateExpired`, `AccountModeMismatch`, `BookMismatch`, `BrokerAmbiguousTimeout`, runner `DomainError`, or unhandled runner exception) pauses/halts the deployment, forces `auto_pause_on_breach = True` unconditionally, sets `requires_manual_resume = True`, disarms the account (and audits/pauses any sibling `LIVE` deployments on that `account_ref` with `requires_manual_resume = True`), and emits `execution.live_circuit_breaker_paused` / `execution.live_mode_violation`. `ExecutionRunnerLoop`, `CircuitBreaker` cooldown, and `ReconcileDeployment` NEVER auto-resume `LIVE`; re-activation requires explicit manual `POST /api/v1/execution/deployments/{id}/resume-live`.

### 6.2 Quant & Safety Hardening Requirements (P0 / P1 / P2 — `quant-data-scientist` GO)

| Priority | Requirement | Enforcement Rule |
|---|---|---|
| **P0** | Fail-close `demo_gate_and_parity_passed` | Require ALL of: `baseline is not None`, `sufficient_sample is True` (using `min_sample_trades=dep.min_paper_trades`, never hardcoded `5`), `orders_queued > 0`, and `status != "high_drift"`. Surface `unpriced_closures_count` on `ParityDriftReport`. |
| **P0** | Idempotent journal SL/TP settlement & UTC daily loss | Retain a `pending_settlement` snapshot (`position_ticket`, `initial_sl`, `initial_risk_dist`, `entry_price`, `volume_lots`, `tick_value`) until `journal` returns the closed trade (`source="mt5"`, keyed by `position_id`); dedupe settlement by `position_ticket`. Compute `r_multiple = net_pnl_usd / initial_risk_usd` strictly from entry `initial_sl` snapshot (`None` if missing or `<= 0`). Use `now.astimezone(UTC).date().isoformat()` for daily loss reset, reset `consecutive_losses` only when `net_pnl_usd > 0`, and attribute settled losses to `trade.close_time.astimezone(UTC).date()`. |
| **P0** | Fail-close non-USD `tick_value` & forbid `allow_min_lot_floor_override` on `real` | In `LIVE` mode, return `SKIPPED_INVALID` if `quote.tick_value is None or quote.tick_value <= 0` (never fall back to `tick_size * contract_size`). Reject/force `allow_min_lot_floor_override=False` on `real` accounts in both `live-preflight` and `PromoteToLive`. Wire `LIVE` sizing and `evaluate_order_guard` strictly to the active `Mandate`. |
| **P1** | Account-level multi-deployment exposure & sibling disarm isolation | Filter siblings by `d.mode == dep.mode`, include in-flight `OPEN_MARKET` `pending_commands` in `combined_open`, and enforce both per-deployment and account-level combined `max_open_positions` and `max_daily_loss_usd`. When a breach calls `arm_account(False)`, audit and pause sibling `LIVE` deployments on that `account_ref` with `requires_manual_resume=True`. |
| **P1** | Strict `no-auto-resume` | For `LIVE`, force `auto_pause_on_breach=True` unconditionally. On ANY breach, `AccountModeMismatch`, `BookMismatch`, `BrokerAmbiguousTimeout`, runner `DomainError`, or unhandled runner exception, persist `requires_manual_resume=True`, disarm account for `LIVE` breaches/mismatches, and NEVER let `CircuitBreaker` cooldown or `ReconcileDeployment` auto-restart `LIVE_RUNNING`. |
| **P2** | Hardened `R2` state reset & `MODIFY_SL_TP` ack discipline | On `Demo -> Real` promotion, clear `open_positions`, `position_states`, `pending_commands`, `pending_settlements`, `daily_realized_loss_usd=0.00`, `consecutive_losses=0`, and `circuit_breaker`; assert `source_demo_account_ref != target_account_ref` when `expected_trade_mode == "real"`; verify `magic_number` uniqueness across `LIVE` deployments on `target_account_ref`. In `step_managed_broker`, only commit `current_sl`/`be_triggered` upon `ACKED_DONE` (tracking only `last_modify_command_id` while `PENDING`). |

### 6.3 Domain Model & Error Codes

- **`execution_service/domain/disclaimer.py`:**
  - `LIVE_RISK_DISCLAIMER_VERSION = "2026-12-v1"`
  - `REQUIRED_DISCLAIMER_CLAUSE_KEYS = ("capital_loss_risk", "algorithmic_execution_risk", "broker_slippage_connectivity_risk", "manual_supervision_responsibility")`
  - `LiveRiskDisclaimer` (frozen dataclass with `version`, `sha256`, `title_en`, `title_es`, `body_en`, `body_es`, `required_clauses`)
  - `DisclaimerAcceptance` (frozen immutable record stored in MongoDB `disclaimer_acceptances`: `id`, `user_id`, `deployment_id`, `disclaimer_version`, `disclaimer_sha256`, `accepted_clauses`, `acknowledged_account_ref`, `consent_phrase`, `accepted_at`)
  - Deterministic `sha256` computed over canonical JSON of version + EN/ES titles/bodies + required clause keys/labels.
- **`execution_service/domain/deployment.py` additive fields:**
  - `source_demo_account_ref: str | None = None`
  - `requires_manual_resume: bool = False`
  - `live_disclaimer_version: str | None = None`
  - `live_disclaimer_accepted_at: datetime | None = None`
  - `live_max_consecutive_losses: int | None = None`
  - `pending_settlements: tuple[PendingSettlement, ...] = ()` (retains `position_ticket`, `initial_sl`, `initial_risk_dist`, `entry_price`, `volume_lots`, `tick_value` until `journal` returns the closed trade)
  - `settled_position_tickets: tuple[str, ...] = ()` (idempotency guard against double-settling a closed ticket)
- **`ParityDriftReport` addition:** `unpriced_closures_count: int = 0` (counts closed broker positions still awaiting real `journal` trade settlement).
- **`execution_service/domain/errors.py` additions:**
  - `RiskDisclaimerRequired` (`400`, `RISK_DISCLAIMER_REQUIRED`)
  - `DisclaimerVersionMismatch` (`409`, `DISCLAIMER_VERSION_MISMATCH`)
  - `LivePreflightFailed` (`409`, `LIVE_PREFLIGHT_FAILED`)
- **8-Check Live Preflight keys (exact order & keys):**
  1. `ea_heartbeat_fresh`
  2. `trade_mode_is_real`
  3. `ea_real_execution_unlocked`
  4. `broker_symbol_verified`
  5. `warmup_bars_ready`
  6. `promotion_readiness_passed`
  7. `demo_gate_and_parity_passed`
  8. `kill_switch_clear`

### 6.4 Cross-Repo HTTP Contract (verbatim)

All responses use `trading_shared` `ok(...)` envelope, `snake_case`:
1. `GET /api/v1/execution/live-disclaimer` (`200`, JWT): `{ version, sha256, title_en, title_es, body_en, body_es, required_clauses: [{ key, label_en, label_es }] }`
2. `GET /api/v1/execution/deployments/{id}/live-preflight?target_account_ref=&target_broker_symbol=` (`200`, JWT, `404` cross-tenant): `{ deployment_id, target_account_ref, target_broker_symbol, ready, required_warmup_bars, available_bars, blocking_reasons, checks: list[{ key, label, passed, reason, detail }] }`
3. `POST /api/v1/execution/deployments/{id}/promote-live` (`200`, JWT, Spec 003 backward-compatible): adds optional `target_account_ref`, `target_broker_symbol`, `max_consecutive_losses` (default 5, 1..50), `allow_min_lot_floor_override` (default false), `disclaimer_acceptance: { disclaimer_version, disclaimer_sha256, accepted_clauses, acknowledged_account_ref } | null` (required when `expected_trade_mode == "real"`).
4. `POST /api/v1/execution/deployments/{id}/resume-live` (`200`, JWT, `404` cross-tenant): returns `{ deployment: DeploymentOut }`.
5. `DeploymentOut` additive fields: `source_demo_account_ref`, `requires_manual_resume`, `live_disclaimer_version`, `live_disclaimer_accepted_at`, `live_max_consecutive_losses`.
6. `GET /api/v1/journal/internal/trades/by-position?user_id=&account_ref=&position_id=` (`200` / `404`, `X-Service-Key`): returns `{ trade: TradeOut }`.

### 6.5 Audit Events (`Spec 009`)

| Action | Trigger |
|---|---|
| `execution.live_disclaimer_accepted` | Immutable `DisclaimerAcceptance` persisted during `promote-live` (`expected_trade_mode == "real"`) |
| `execution.live_circuit_breaker_paused` | `LIVE_RUNNING` paused/halted due to daily loss limit, consecutive losses, `MandateExpired`, `BookMismatch`, or runner exception (`requires_manual_resume=True`) |
| `execution.live_mode_violation` | `LIVE_RUNNING` observes `trade_mode != "real"` or missing real execution unlock; deployment halted with `requires_manual_resume=True` |

## 7. Open Questions

- None blocking implementation. `R1–R4` and the exact HTTP contract were locked and pre-authorized by the owner on `2026-12-21`.
- Future follow-up (out of scope here): periodic disclaimer version bump notification banner for already-running `LIVE_RUNNING` bots when `LIVE_RISK_DISCLAIMER_VERSION` changes.

## 8. Done when (Acceptance Criteria)

1. `step_managed_broker` executes both `BROKER_DEMO` and `LIVE` with closed-bar dedup, auto-reconcile, dynamic `Decimal` sizing, `ExecutionGuards`, monotonic BE/ATR/R trailing, weekend skip, `strict_magic=True`, `magic`-scoped `HALT`/`FLATTEN_ALL`, and `Mandate` enforcement.
2. `POST /promote-live` supports optional `target_account_ref`/`target_broker_symbol`, preserves `source_demo_account_ref`, clears `open_positions`/`position_states`/`pending_commands`/`pending_settlements`, resets `daily_realized_loss_usd=0.00`/`consecutive_losses=0`/`circuit_breaker`, verifies `source_demo_account_ref != target_account_ref` and `magic_number` uniqueness on `target_account_ref` for `real`, forces `allow_min_lot_floor_override=False` on `real`, retains `magic_number`, and stays 100% backward-compatible with Spec `003` `expected_trade_mode="demo"`.
3. Promoting with `expected_trade_mode == "real"` rejects missing/incomplete disclaimer (`400 RISK_DISCLAIMER_REQUIRED`), stale version/hash (`409 DISCLAIMER_VERSION_MISMATCH`), wrong `consent_phrase` (`400 MANDATE_REJECTED`), or failed 8-check preflight (`409 LIVE_PREFLIGHT_FAILED`, including fail-closed `demo_gate_and_parity_passed` requiring `baseline is not None`, `sufficient_sample` vs `dep.min_paper_trades`, `orders_queued > 0`, and `status != "high_drift"`); valid promotions persist immutable `DisclaimerAcceptance` in `disclaimer_acceptances` and emit `execution.live_disclaimer_accepted`.
4. `GET /api/v1/journal/internal/trades/by-position` requires `X-Service-Key`, returns `404` on cross-tenant/missing position, and enables idempotent `ReconcileDeployment` settlement using `pending_settlements` snapshots (`source="mt5"`, `r_multiple = net_pnl_usd / initial_risk_usd` from entry `initial_sl` snapshot, UTC `date()` resets and `close_time` attribution, `consecutive_losses` reset only on `net_pnl_usd > 0`), surfacing `unpriced_closures_count` on `ParityDriftReport`.
5. `LIVE` sizing returns `SKIPPED_INVALID` if `quote.tick_value is None or quote.tick_value <= 0` (no `tick_size * contract_size` fallback), enforces active `Mandate` + account-level combined `max_open_positions`/`max_daily_loss_usd` (filtering siblings by `d.mode == dep.mode` and counting in-flight `OPEN_MARKET` `pending_commands`), and commits `current_sl`/`be_triggered` only on `ACKED_DONE`.
6. Any `LIVE_RUNNING` breach, `AccountModeMismatch`, `BookMismatch`, `BrokerAmbiguousTimeout`, runner `DomainError`, or unhandled exception forces `auto_pause_on_breach=True`, sets `requires_manual_resume = True`, calls `arm_account(False)` and pauses/audits sibling `LIVE` deployments on that `account_ref` with `requires_manual_resume = True`, and is NEVER auto-resumed by `ExecutionRunnerLoop`, `CircuitBreaker` cooldown, or `ReconcileDeployment`; explicit `POST /resume-live` re-activates after checking mandate/mode/kill-switch.
7. Cross-tenant requests return `404`; `discovery_sandbox` JWTs return `403`.
8. Acceptance test `tests/acceptance_services/test_spec018_live_real_money_pipeline.py`, full backend `pytest`, `ruff check`, `ruff format --check`, and `docs/CHANGELOG.md` pass cleanly.
