# 017 — Autonomous Strategy Self-Exploration & Continuous Improvement Loop (design)

- **Status:** draft
- **Date:** 2026-12-18
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/017-continuous-strategy-evolution-ui/design.md`
- **Services touched:** `strategy-discovery` (`8011` or module inside `strategies` `8006`), `strategies` (`8006`), `backtester` (`8007`), `execution` (`8008`, read-only `ParityDriftReport`), `audit` (`8010`)
- **Depends on:** [010](../010-backtest-rigor-and-trade-inspector/design.md) (`BenchmarkSuite`, `CostSensitivityReport`, `PeriodStabilityReport`, DSR), [014](../014-strategy-builder/design.md) (closed `StrategyDefinition` AST, 14 causal indicators, 7 blueprints), [015](../015-guided-strategy-discovery-agent/design.md) (`discovery_sandbox`, Quality-Diversity archive, random-anchor), [016](../016-broker-demo-execution-and-parity/design.md) (`ParityDriftReport`, `broker_demo` lifecycle)

## 1. Intent

Markets shift regimes across years (for example, strategies that thrive in `2025` trending gold or index volatility may decay in `2026` mean-reverting sessions, and vice versa). Spec `015` introduces on-demand, user-guided discovery campaigns; Spec `016` introduces autonomous `broker_demo` execution and live drift monitoring. What remains missing is a **scheduled, self-improving evolutionary loop** that continuously:

1. **Monitors Live/Demo Decay:** Reads Spec `016` `ParityDriftReport` and rolling window health of active strategies.
2. **Evolves Challengers Safely:** Uses clean-room **MAP-Elites (Quality-Diversity) + Multi-Objective Pareto Evolution** over Spec `014` AST rules and Spec `010` `RiskConfig` / `ExecutionGuards` to discover or refine challengers that beat an explicit **Benchmark Hurdle Rate** (e.g., `10% EA` fixed-income CDT) across multiple symbols (`XAUUSD`, `EURUSD`, `GBPUSD`, `USDJPY`, `NAS100`, `US30`) and timeframes (`H1`, `H4`, `D1`).
3. **Defeats Data Snooping & Overfitting:** Enforces an **Untouched Rolling Holdout Vault** (locked out-of-sample tail never touched during mutation), a **Global Cumulative Trial Ledger (`M_global`)** for honest `Deflated Sharpe Ratio (DSR)`, **Random-Anchor Placebo Control** (`SSRN:7428398`), and **Portfolio Correlation Diversification** (`corr < 0.4` against existing champions) before surfacing any Challenger for human approval.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Scheduled Evolution Engine (`EvolutionSchedule`):** Periodic cron/interval runner (`weekly` or `biweekly` per owner budget) executing bounded AST mutations (indicator swaps, HTF `D1`/`H4` trend gates, `AtrPercentileRegime` filters, `RiskConfig` SL/RR/BE/trailing perturbations) inside an isolated `discovery_sandbox` scope on real ingested MT5 candles.
- **Multi-Objective Pareto & Hurdle Gate:** Ranks candidates by `(CAGR / % EA, OOS Sharpe, Max DD <= cap, 1.5x Cost Return > 0, Portfolio Diversification Score)` and compares every survivor explicitly against the user's configured `benchmark_hurdle_ea_pct` (e.g., `10.0% EA` CDT).
- **Untouched Rolling Holdout Vault:** Reserves the most recent `15%–20%` (or rolling `90–180` days) as a sealed **Vault** evaluated **only once** for final Challenger graduation — mutations never see Vault metrics.
- **Global Cumulative `M_global` & Honest `DSR`:** Persists an append-only ledger of every trial ever evaluated per `(family, symbol, timeframe)` lineage so `effective_trials_count` can never be reset across generations.
- **Decay Trigger from Spec `016`:** Automatically queues a targeted re-optimization / challenger search when an active `broker_demo` deployment reports `status == "high_drift"` or `20`-trade rolling expectancy turns negative.
- **Champion / Challenger Shadow Promotion:** Surfaces graduated Challengers side-by-side against the current Champion with a plain-language executive summary and 1-click **"Adopt Challenger to Main / MT5 Demo"** (human-approved).

**Non-goals**
- Auto-promoting any evolved Challenger to `LIVE` real-money capital or replacing an active `LIVE` bot without explicit human sign-off and a fresh Spec `003` `Mandate`.
- Generating arbitrary Python/MQL5 code outside Spec `014` `StrategyAstValidator`.
- Using synthetic bars when real MT5 candles are absent.

**Anti-goals**
- Running evolutionary search directly on the untouched Holdout Vault (*holdout leakage*).
- Resetting `M_global` between weekly runs (*p-hacking / DSR inflation*).
- Unbounded CPU/DB loops that starve `backtester` (`8007`) or `execution` (`8008`) during live trading hours.
- Deploying 5 highly correlated clones of the same `XAUUSD` rule onto one portfolio.

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** Pure Python (`stdlib` + `numpy`) evolutionary operators, Pareto ranking, correlation math, and MAP-Elites grid live in `domain/`.
- **SaaS-safe licenses (`docs/integrations/README.md`):** Clean-room `stdlib` / `numpy` evolutionary loop (zero `GPL`/`AGPL` dependencies).
- **Resource & Multi-tenancy (`.agents/rules/security.md`):** Strict per-user `trial_budget_per_run` cap (`<= 50`), `max_concurrent_runs = 1`, `404` cross-tenant isolation, and `403` sandbox execution lock (`015`/`016`).
- **Auditability (`Spec 009`):** Record `audit_events` for `evolution.schedule_created`, `evolution.generation_completed`, `evolution.decay_triggered`, `evolution.challenger_graduated`, and `evolution.challenger_adopted`.

## 4. Research

| Pattern | License | Role | Verdict |
|---|---|---|---|
| MAP-Elites Quality-Diversity + Pareto Front (`QuantEvolve`-style) | Clean-room `stdlib`/`numpy` | Maintains diverse niches across styles/timeframes instead of converging to one overfit peak | **Adopted** |
| Sealed Rolling Holdout Vault + Global `M_global` DSR | Clean-room `stdlib` | Prevents iterative overfitting across repeated weekly evolution cycles | **Adopted** |
| Unsupervised Auto-Live Replacement | N/A | Violates `Mandate`/`HALT` human-in-the-loop safety model | **Rejected** |

## 5. Approaches

1. **Scheduled Sandbox Evolution + Sealed Holdout Vault + Human-Approved Champion/Challenger Adoption (Chosen):**
   - *Pros:* Continuous discovery and decay response without risking live capital or leaking the OOS vault; builds directly on `014` AST, `015` sandbox/QD, and `016` `ParityDriftReport`.
   - *Cons:* Requires careful compute-budget scheduling so overnight/weekend runs do not compete with live `execution`.
2. **Online Weight Adaptation Inside Live `execution`:**
   - *Pros:* Instant parameter shifts.
   - *Cons:* Breaks version immutability (`definition_sha256`), invalidates backtest-vs-demo parity, and creates silent live drift. *Rejected.*

## 6. Design Highlights

- **`EvolutionProgram`:** `id`, `user_id`, `name`, `status` (`active | paused`), `cron_schedule`, `target_symbols`, `target_timeframes`, `benchmark_hurdle_ea_pct: Decimal` (default `10.0`), `max_drawdown_cap_pct: Decimal`, `risk_pct_per_trade: Decimal`, `weekly_trial_budget: int`, `holdout_vault_ratio: Decimal` (`0.20`), `global_trials_count: int`.
- **`EvolutionGeneration` & `ChallengerCandidate`:** Tracks generation index, parent `strategy_version_id`, mutation operator (`add_htf_filter | tune_atr_sl_rr | adjust_adx_regime | recombine_ast_subtree`), Vault metrics, `dsr_global`, `corr_vs_active_bots`, `beats_hurdle_ea: bool`, and status (`archived | vault_tested | graduated | adopted | rejected`).
- **Endpoints (`/api/v1/evolution/*`):** CRUD for `EvolutionProgram`, `POST .../run-now`, `GET .../archive` (MAP-Elites / Pareto leaderboard), `GET .../challengers`, and `POST .../challengers/{id}/adopt` (clones into main account ready for Spec `016` `MT5 DEMO` handoff).

## 7. Open decisions (for owner approval before implementation)

- **D1 — Cadence & Compute Window:** Run continuous evolution exclusively during **weekend FX market closures** (`Sat 00:00`–`Sun 20:00 UTC`) by default, OR allow configurable daily overnight runs?
- **D2 — Hurdle Rate Benchmark:** Confirm default hurdle `benchmark_hurdle_ea_pct = 10.0%` (`CDT 10% EA` compound annualized benchmark) + `max_drawdown_cap_pct = 15.0%` as the primary Challenger graduation filter?
- **D3 — Auto-Shadow in `MT5 DEMO`:** Keep **manual 1-click adoption** to `MT5 DEMO` (`Spec 016`) by default, OR allow optional auto-launching a `0.25%`-risk Shadow Challenger in `broker_demo` when a Champion decays?
- **D4 — Holdout Vault Rotation:** Refresh the `20%` Holdout Vault boundary every `90` days (burning that `M_global` generation counter cleanly) vs. fixed user-triggered rotation?

## 8. Done when

1. An `EvolutionProgram` runs a multi-generation loop over real MT5 candles without touching the sealed Holdout Vault during mutation, evaluates finalists once on the Vault with cumulative `M_global` DSR, and flags only Challengers beating `benchmark_hurdle_ea_pct` (`10% EA`), `1.5x` costs, and correlation checks.
2. When a `Spec 016` `broker_demo` bot emits `high_drift`, the evolution loop triggers a targeted challenger generation and surfaces a side-by-side Champion vs. Challenger comparison.
3. No Challenger can enter `LIVE` without explicit user adoption, `Spec 016` `MT5 DEMO` validation, and `Spec 003` `Mandate`.
