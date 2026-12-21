# 015 — Guided Autonomous Strategy Discovery Agent (design)

- **Status:** draft
- **Date:** 2026-12-18
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/015-guided-strategy-discovery-ui/design.md`
- **Services touched:** `auth` (`8001`, scoped `discovery_sandbox` account provisioning), `strategies` (`8006`, template + `custom_dsl` creation/versioning/blueprints), `backtester` (`8007`, Spec `010` rigor runs, random-anchor benchmark control, cumulative `M` tracking), `audit` (`8010`, lifecycle/adoption audit trail), and new/hosted `strategy-discovery` orchestrator + optional Playwright `DiscoveryBrowserRunnerPort`
- **Depends on:** [001](../001-service-migration/design.md) (`auth`), [003](../003-strategy-backtest-live/design.md) (`strategies`, `backtester`, `Mandate`, `HALT`), [009](../009-observability-and-audit-trail/design.md) (`audit_events`, `X-Request-ID`), [010](../010-backtest-rigor-and-trade-inspector/design.md) (`OhlcvIntegrityValidator`, `BenchmarkSuite`, `CostSensitivityReport`, `PeriodStabilityReport`, `RiskConfig`, `ExecutionGuards`), [011](../011-contextual-help-and-tutorials/design.md) (help topic IDs), [014](../014-strategy-builder/design.md) (closed `StrategyDefinition` JSON AST, 14 causal indicators, 7 Starter Blueprints, `promotion-readiness`)
- **Related research:** [2025-2026-quant-master-merged-report.md](../../trading-ai-lab/research/2025-2026-quant-master-merged-report.md) (`QuantEvolve` Quality-Diversity, Kurth/Bouchaud `H1/H4` FX horizon rule, BacktestingMax `BE >= 1.5R` / wide trail rule, Fetna random-anchor control, `DSR > 0.95` under cumulative trial count `M`)

## 1. Intent

Specs [003](../003-strategy-backtest-live/design.md), [010](../010-backtest-rigor-and-trade-inspector/design.md), and [014](../014-strategy-builder/design.md) give traders deterministic simulation rigor and a closed zero-lookahead Custom Strategy Builder (`14` indicators, `7` blueprints, and curated templates), yet finding a strategy variant that actually survives real spreads, slippage, out-of-sample splits, and `1.5x` transaction costs still requires manually guessing dozens of template/blueprint/parameter combinations.

This spec defines a **Guided Autonomous Strategy Discovery Agent** that collaborates with the trader rather than acting as an opaque black box:
1. **Structured Discovery Intake (Human-in-the-Loop):** Before running a single test, the agent asks the user targeted preference questions with curated, selectable option cards (trading style, preferred symbols with real MT5 candle availability, timeframe with empirical cost warnings, max drawdown/risk budget, exit style, search scope across templates + blueprints + new composed `custom_dsl` rules, and trial budget `M`). The agent **never chooses everything unilaterally**.
2. **Optional Isolated Financial Sandbox Account:** Upon explicit user approval, provisions a dedicated `discovery_sandbox` user account linked to the parent `owner_user_id` (and referencing/copying the parent's real MT5 OHLCV history — never synthetic bars) so exploratory campaigns never clutter the trader's primary portfolio/strategy list.
3. **Iterative Exploration Loop (Browser UI Mode & API Worker Mode):** Evaluates templates (`ema_atr_trend`, `rsi_mean_reversion`, `london_ny_breakout_rr`), Spec `014` Starter Blueprints (`v1` + `v2`), bounded parameter perturbations (`BE >= 1.5R`, `ATR` SL/trail adjustments), and newly generated `custom_dsl` AST candidates via the exact UI flows (`/auth/register`, `/strategies`, `/strategies/builder`) using Playwright (`DiscoveryBrowserRunnerPort`) and/or a fast orchestrated backend worker — all tracked under an honest cumulative trial counter `M` for `Deflated Sharpe Ratio (DSR)`.
4. **Stakeholder-Readable Ranking & Safe Adoption:** Surfaces surviving candidates ranked by Quality-Diversity (family, `oos_net_profit`, `cost_1_5x_return_pct`, `oos_sharpe`, `skill_percentile`, random-anchor pass, and honest `DSR`), presents a plain-language executive verdict for each candidate, and lets the user **1-click adopt** a winning candidate into their main account (without bypassing `promotion-readiness`, `Mandate`, or `HALT`).

## 2. Goals, non-goals, anti-goals

**Goals**
- **Interactive Guided Intake (`GET /intake/schema`):** Structured multi-step preference options covering:
  1. *Trading Styles:* `trend_tsmom`, `breakout`, `mean_reversion`, `session_liquidity_sweep`, `smc_bos_fvg`, `balanced_mix` (multi-select).
  2. *Timeframes:* `M15`, `H1`, `H4`, `D1` (with `M1`/`M5` disabled or flagged with high empirical friction warning `Cost/SL > 15%`).
  3. *Symbols:* dynamically populated from real ingested MT5 symbols in `backtester` (e.g., `EURUSD`, `GBPUSD`, `USDJPY`, `XAUUSD`, `NAS100`), never synthetic pairs.
  4. *Risk & Drawdown Envelope:* `max_drawdown_cap_pct` (e.g., `5%`, `10%`, `15%`), `risk_pct_per_trade` (`0.25%`, `0.5%`, `0.75%`, `1.0%`), `exit_preference` (`deferred_be_1_5r`, `wide_atr_trail_2x`, `hybrid_both`, `legacy_be_1_0r_test`).
  5. *Exploration Scope & Budget:* toggle `curated_templates`, `starter_blueprints`, `compose_custom_dsl`, trial budget `M` (`10`, `25`, `50`), validation mode (`is_oos_split` for screening, `walk_forward` 4-fold for finalists), execution driver (`api_worker`, `browser_playwright`, or `browser_spotlight_plus_worker`), and `use_sandbox_account` toggle.
- **Explicit Approval Gate:** `POST /campaigns` creates a `pending_approval` campaign containing the full human-readable Experiment Plan + estimated runtime; execution only starts after `POST /campaigns/{id}/approve-and-start`.
- **Isolated Financial Lab / Sandbox Account (`auth` `8001`):** Optional `POST /api/v1/auth/sandbox-accounts` creates a scoped `discovery_sandbox` account linked to `owner_user_id` (strict quota max active sandboxes per parent, e.g., `3`), inheriting read-only/copied real MT5 candles from the owner without risking main account state.
- **Dual Execution Drivers (`DiscoveryBrowserRunnerPort` + `ApiDiscoveryWorker`):**
  - *Browser Automation Mode (Playwright):* Logs in (or registers the sandbox account via UI), navigates `/strategies` and `/strategies/builder`, selects templates/blueprints/custom conditions via deterministic `data-testid` hooks, triggers Spec `010` backtests, captures milestone step logs/screenshots, and pauses cleanly on unexpected UI errors.
  - *API Worker Mode:* Calls `strategies` (`8006`) and `backtester` (`8007`) directly with strict concurrency throttling (`1`–`2` active runs at a time to prevent upstream timeouts) and pause/resume/cancel lifecycle control.
- **Quant Anti-Overfitting Safeguards:**
  - *Quality-Diversity Search Archive:* Avoids testing 25 near-identical clones; balances coverage across selected strategy families (`trend`, `breakout`, `mean_reversion`, `session_sweep`, `smc`).
  - *Honest Cumulative `M` (`effective_trials_count`):* Automatically increments and passes the true campaign trial count `M` into `PeriodStabilityReport` so `DSR` cannot be gamed by reporting `M = 1` on the best variant.
  - *Random-Anchor Control (`010 v2` hook):* Automatically runs a shifted-session placebo test on any finalist using `SessionRangeBox` or `IN_SESSION_UTC` to reject generic volatility artifacts (`SSRN:7428398`).
  - *Strict Candidate Graduation Gate:* Flags a candidate as `qualified` only if `data_integrity_passed == true`, `total_trades >= min_trades`, `oos_trades >= min_oos_trades`, `oos_net_profit > 0`, `cost_1_5x_return_pct > 0`, `max_drawdown_pct <= max_drawdown_cap_pct`, `skill_percentile >= 70`, and random-anchor check passes (with explicit `DSR` badge).
- **1-Click Safe Adoption:** `POST /campaigns/{id}/candidates/{trial_id}/adopt` clones the validated `StrategyDefinition` / `template_key` + `RiskConfig` + `ExecutionGuards` into the parent `owner_user_id`'s main account as a draft `v1` strategy and notifies the trader to run final verification before `paper` or `live`.

**Non-goals**
- Letting the discovery agent automatically deploy strategies to `paper` or `live`, create/sign a `Mandate`, or override `HALT`.
- Generating or modifying Python strategy code dynamically (`eval()`, `exec()`, or LLM-written Python functions) — all discovered custom strategies MUST be closed Spec `014` `StrategyDefinition` JSON ASTs validated by `StrategyAstValidator`.
- Generating synthetic, simulated, or random OHLCV candles when MT5 data is absent or insufficient.
- Unsupervised multi-user spam registration (public `/auth/sign-up` remains human-gated; automated sandbox creation requires an authenticated parent `user_id` and quota limits).

**Anti-goals**
- Having the agent pick style, symbols, timeframe, and risk tolerance completely without user input or pre-execution confirmation.
- Resetting `effective_trials_count` to `1` for winning finalists (*multiple-testing / p-hacking*).
- Launching unbounded parallel backtest storms that exhaust `backtester`/`strategies` (`max_concurrent_runs` must be bounded).
- Storing or passing `403` instead of `404` on cross-tenant campaign/trial lookups.
- Presenting a strategy with `N_oos < 15` or negative `1.5x` cost return as "ready for live capital".

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `domain/` contains pure Python search-space parameterization, Quality-Diversity archive math, candidate scoring, and intake validation (`stdlib` only — zero Motor/FastAPI/Playwright/HTTP imports). Playwright browser automation sits strictly behind an adapter implementing `DiscoveryBrowserRunnerPort`.
- **Multi-tenancy & Sandbox Isolation (`.agents/rules/security.md`):** Every `DiscoveryCampaign` and `DiscoveryTrial` carries `owner_user_id` (and optional `sandbox_user_id`). Cross-tenant lookups return `404 NOT_FOUND`. A `discovery_sandbox` account CANNOT access `/api/v1/execution/*` live endpoints (`live_disabled = True` at policy level).
- **Real data precondition:** Before campaign start, verify `backtester` has sufficient real MT5 candles (`>= warmup_bars + min_evaluation_bars`, e.g., `>= 2,000` bars) for every requested `(symbol, timeframe)`; abort cleanly with an actionable sync-from-MT5 prompt if missing.
- **Auditability (`Spec 009`):** Record `audit_events` (`8010`) for `discovery.sandbox_created`, `discovery.campaign_started`, `discovery.campaign_paused`, `discovery.campaign_completed`, and `discovery.candidate_adopted` with `X-Request-ID` propagation.
- **API contracts (`.agents/rules/api-contracts.md`):** `trading_shared` `ok(...)` / `AppError` envelopes, `snake_case` JSON, ISO-8601 UTC `Z` timestamps, English-only API codes/errors.
- **SaaS-safe licenses (`docs/integrations/README.md`):** Playwright (`Apache-2.0`), clean-room evolutionary/Quality-Diversity search (`stdlib`/`numpy`), or `Optuna` (`MIT`) only; zero `GPL`/`AGPL`/`Commons-Clause` dependencies.

## 4. Research

| Component / Pattern | License | Fit & Role | Verdict |
|---|---|---|---|
| Quality-Diversity archive (MAP-Elites / `QuantEvolve`-style family × drawdown grid) in pure Python | Own clean-room code | Prevents collapsing all `M` trials onto one narrow overfit peak; enforces diversity across trend, breakout, sweep, and mean-reversion families | **Adopted** |
| Closed AST mutation over Spec `014` `StrategyDefinition` (`14` causal indicators) | Own clean-room code | Guarantees every discovered custom rule is deterministic, `0`-lookahead, inspectable in `/strategies/builder`, and identical in `backtester`/`execution` | **Adopted** |
| `Playwright` (`DiscoveryBrowserRunnerPort`) driving actual Nuxt `/strategies` & `/strategies/builder` | Apache-2.0 | Lets the user visually watch and verify the agent operating the real web app (login/sandbox, UI editing, backtest trigger, screenshots) | **Adopted** (behind `Port`, optional toggle per D1) |
| Honest cumulative `effective_trials_count = M` + Random-Anchor Control (`SSRN:7428398`) | Own clean-room code | Eliminates illusory high Sharpes from unrecorded multiple testing and false session-window luck | **Adopted** |
| Unconstrained LLM coding agent writing arbitrary Python / PineScript | Proprietary / risky | Violates zero-`eval()` boundary, high lookahead risk, breaks Spec `003`/`010`/`014` parity | **Rejected** |

## 5. Approaches

1. **Human-Guided Intake + Approval Gate + Quality-Diversity Explorer with Dual Browser/Worker Runners (Chosen):**
   - *Pros:* User stays in control via structured preference choices and explicit approval; sandbox account isolates lab experiments; Browser mode proves end-to-end UI reality while API worker provides fast reliable throughput; every trial undergoes Spec `010` rigor + honest `M` DSR + random-anchor testing.
   - *Cons:* Requires clean `data-testid` attributes on existing `/auth/register`, `/strategies`, and `/strategies/builder` pages and careful concurrency throttling on `backtester`.
2. **Fully Autonomous Black-Box Bot ("pick account, search everything, return 1 strategy"):**
   - *Pros:* Fewer initial clicks.
   - *Cons:* Directly violates user preference (picks arbitrary styles/timeframes/risk), invites massive multiple-testing bias (`M` explosion), and easily burns hours on unwanted `M1` noise strategies. *Rejected.*
3. **Pure Browser-Only Runner (no API worker option):**
   - *Pros:* Single runner path.
   - *Cons:* Slow (`10`–`15x` slower per `50`-trial grid), fragile if headless browser restarts mid-overnight campaign, harder unit/acceptance testing. *Rejected for sole path — hybrid Worker + Browser Runner chosen (see Open Decision D1).*

## 6. Design

### 6.1 Domain Model (`domain/`)

- **`IntakeQuestionnaire` / `IntakeAnswers`:**
  - `preferred_styles: list[Literal["trend_tsmom", "breakout", "mean_reversion", "session_liquidity_sweep", "smc_bos_fvg"]]` (1..5 selected; cannot be empty)
  - `symbols: list[str]` (1..5 real MT5 symbols verified against `backtester` candle inventory)
  - `timeframes: list[Literal["M15", "H1", "H4", "D1"]]` (`M1`/`M5` rejected by default unless explicitly unlocked with friction warning)
  - `max_drawdown_cap_pct: Decimal` (`3.0..30.0`, default `12.0`)
  - `risk_pct_per_trade: Decimal` (`0.25..2.0`, default `0.75`)
  - `exit_preference: Literal["deferred_be_1_5r", "wide_atr_trail_2x", "hybrid_both"]` (defaults `BE=1.5R` / `trail=2.0 ATR` from 2025–2026 empirical audit)
  - `search_sources: list[Literal["template", "blueprint", "composed_custom_dsl"]]`
  - `trial_budget: int` (`5..60`, default `20`)
  - `execution_driver: Literal["api_worker", "browser_playwright", "hybrid_spotlight"]`
  - `use_sandbox_account: bool` (default `true`)
  - `min_oos_trades: int` (default `30`), `min_cost_1_5x_return_pct: Decimal` (default `0.0`)
- **`DiscoveryCampaign`:**
  - `id: str`, `owner_user_id: str`, `sandbox_user_id: str | None`, `name: str`
  - `status: Literal["pending_approval", "running", "paused", "completed", "failed", "cancelled"]`
  - `intake: IntakeAnswers`, `planned_families: list[str]`, `trial_budget: int`, `trials_completed: int`
  - `cumulative_effective_trials: int` (monotonically incremented across trials for honest DSR)
  - `best_qualified_trial_id: str | None`, `summary_en: str | None`, `summary_es: str | None`
  - `created_at`, `approved_at`, `completed_at`, `updated_at`
- **`DiscoveryTrial`:**
  - `id: str`, `campaign_id: str`, `owner_user_id: str`, `execution_user_id: str`
  - `trial_index: int` (`1..M`), `family: str`, `source_kind: Literal["template", "blueprint", "composed_custom_dsl"]`
  - `strategy_id: str`, `strategy_version_id: str`, `backtest_run_id: str | None`
  - `symbol: str`, `timeframe: str`, `params_or_ast_summary: dict[str, Any]`
  - `metrics_snapshot: dict[str, Any]` (`total_trades`, `oos_trades`, `net_profit`, `oos_net_profit`, `profit_factor`, `sharpe_ratio`, `oos_sharpe`, `max_drawdown_pct`, `cost_1_5x_return_pct`, `breakeven_friction_mult`, `skill_percentile`, `deflated_sharpe_ratio`, `random_anchor_passed`)
  - `verdict: Literal["queued", "running", "qualified", "rejected_cost", "rejected_oos", "rejected_drawdown", "rejected_sample", "rejected_anchor", "failed"]`
  - `stakeholder_rationale_en: str`, `stakeholder_rationale_es: str`
  - `browser_artifacts: list[dict[str, str]]` (step trace + optional sanitized screenshot path for browser mode)

### 6.2 HTTP API Endpoints (`/api/v1/discovery/*` & `/api/v1/auth/sandbox-accounts`)

- **Auth (`8001`):**
  - `POST /api/v1/auth/sandbox-accounts` — authenticated parent user creates an isolated `discovery_sandbox` user (`account_kind="discovery_sandbox"`, `parent_user_id=user.id`, `live_trading_allowed=False`, scoped token) + triggers real MT5 candle link/copy from `owner_user_id`. Enforces max `3` active sandbox accounts per owner.
  - `GET /api/v1/auth/sandbox-accounts` & `DELETE /api/v1/auth/sandbox-accounts/{sandbox_user_id}` — list/revoke owner's sandbox accounts (`404` if not owned).
- **Discovery (`strategy-discovery` or `strategies`):**
  - `GET /api/v1/discovery/intake/schema` — returns curated question steps, option metadata, default empirical recommendations (`BE=1.5R`, `H1/H4`), available real MT5 `(symbol, timeframe, bar_count)` inventory, and warnings.
  - `POST /api/v1/discovery/campaigns` — validates intake + verifies real candle inventory, generates deterministic experiment plan (`pending_approval`).
  - `POST /api/v1/discovery/campaigns/{campaign_id}/approve-and-start` — provisions sandbox account if requested, starts async discovery loop (`running`).
  - `GET /api/v1/discovery/campaigns` & `GET /api/v1/discovery/campaigns/{campaign_id}` — campaign status, progress, and stakeholder summary (`404` cross-tenant).
  - `GET /api/v1/discovery/campaigns/{campaign_id}/trials` — paginated Quality-Diversity leaderboard and full trial metrics (`20/page`).
  - `POST /api/v1/discovery/campaigns/{campaign_id}/pause | resume | cancel` — deterministic campaign lifecycle controls.
  - `POST /api/v1/discovery/campaigns/{campaign_id}/candidates/{trial_id}/adopt` — clones winning candidate into `owner_user_id`'s main strategies repository as a draft `v1` (with `adoption_source_trial_id` metadata) and logs `discovery.candidate_adopted`.

### 6.3 Candidate Generation & Mutation Engine

Within the user's selected `preferred_styles`, `timeframes`, and `exit_preference`:
1. **Seed Phase (First ~30% of `M`):** Runs baseline templates and Spec `014` Starter Blueprints filtered to user preferences, applying the empirical exit defaults (`be_trigger_r = 1.5` or `trail_mode = "atr", trail_atr_mult = 2.0`, `max_spread_to_sl_ratio <= 0.12`).
2. **Guided Perturbation Phase (~40% of `M`):** Perturbs key bounded parameters (`timeframe` shift `M15 → H1/H4`, `sl_atr_mult ∈ {1.25, 1.5, 2.0}`, `target_rr ∈ {2.0, 2.5, 3.0}`, HTF filter `HigherTimeframeEMA(H4/D1)` addition, `ADX` bounded `20..45` or rollover `ADX[0] < ADX[1]`, `AtrPercentileRegime` bounds).
3. **AST Composition Phase (~30% of `M`, when `composed_custom_dsl` enabled):** Composes new valid Spec `014` AST combinations pairing a regime gate + structural/momentum trigger + causal filter, passing every candidate through `StrategyAstValidator` before persisting or testing.

## 7. Security, multi-tenancy & risk controls

- **Sandbox Hard Quarantine:** `discovery_sandbox` JWT claims carry `account_kind="discovery_sandbox"` and `live_trading_allowed=False`; `execution` (`8008`) MUST reject any deployment request (`start-paper` or `promote-live`) from a `discovery_sandbox` token with `403 SANDBOX_EXECUTION_FORBIDDEN`. Only explicitly adopted strategies in the parent account can enter the Spec `014` `promotion-readiness` → `003` workflow.
- **No Unattended Credential Harvesting:** Playwright driver uses a short-lived, scope-restricted sandbox session token or ephemeral per-campaign credentials stored encrypted at rest; never scrapes or stores the user's primary MT5 broker password.
- **Concurrency & Resource Guardrails:** Hard cap `max_concurrent_backtests_per_campaign = 1` (sequential queue with bounded timeout) and `max_active_campaigns_per_user = 1` so UI/background loops never trigger `503 UPSTREAM_UNAVAILABLE` under heavy M15 backfills.

## 8. Acceptance criteria

1. A user opens `/strategies/discovery`, answers the guided intake wizard (choosing styles, symbols, timeframes, risk envelope, and trial budget), reviews the generated plan, and cannot run the loop before clicking Approve.
2. When `use_sandbox_account=true`, an isolated `discovery_sandbox` account is provisioned under `owner_user_id` (capped at quota), inherits real MT5 candles only, and is blocked from `execution` live/paper endpoints.
3. The agent executes up to `M` trials across templates, blueprints, and composed `custom_dsl` rules (via API Worker and/or Playwright Browser Mode), incrementing `effective_trials_count = M` honestly on every run.
4. Every candidate undergoes Spec `010` rigor (`is_oos_split`, `BenchmarkSuite`, `CostSensitivity 0x..3x`) plus Random-Anchor verification on session strategies; rejected candidates clearly state *why* (`rejected_cost`, `rejected_oos`, `rejected_drawdown`, `rejected_sample`, `rejected_anchor`).
5. Adopting a qualified candidate clones it into the owner's main account as a draft strategy ready for Spec `014` inspection/editing and Spec `010` walk-forward verification, with an audit event in `audit_events`.
6. Cross-tenant campaign/trial/sandbox requests return `404`.

## 9. Open decisions (for owner approval before implementation)

- **D1 — Execution Mode Scope in v1:** Should **v1** ship **both** *Fast API Worker Mode* + *Playwright Browser Automation Mode* (visibly driving `/auth/register`, `/strategies`, and `/strategies/builder` with live step trace & screenshots), OR ship *Fast API Worker + Live UI Monitor* in v1 and add the *Playwright Browser Driver* in v1.1?
- **D2 — Backend Service Placement:** Should the discovery orchestrator live inside a dedicated `strategy-discovery` microservice (port `8011`) OR as an async sub-module inside `strategies` (`8006`)?
- **D3 — Sandbox Account Retention Policy:** Keep up to `3` persistent sandbox accounts per user (with manual delete in UI) OR auto-archive/purge sandbox accounts after `30` days?
- **D4 — Minimum Qualification Thresholds:** Confirm default graduation thresholds: `min_oos_trades = 30`, `cost_1_5x_return_pct > 0`, `oos_sharpe >= 0.50`, `skill_percentile >= 70`, `random_anchor_passed = true` for session rules, and explicit DSR warning banner whenever `deflated_sharpe_ratio < 0.95`?
