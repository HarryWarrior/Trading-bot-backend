# 013 — Hybrid AI Strategies (ML, DL, RL, GenAI) & Empirical Backtest Benchmarking (design)

- **Status:** draft
- **Date:** 2026-12-17
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/013-hybrid-ai-strategies-ui/design.md`
- **Services touched:** `backtester` (empirical benchmark suite, cost sensitivity sweep, OHLCV integrity, multi-period stability), `strategies` (`HybridStrategySpec` 4-slot composition & fusion engine), `ml-lab` ([006](../006-ml-strategy-lab/design.md), extended with multi-paradigm `ModelTrainerPort` for Classical ML, Deep Learning, and guarded RL + anti-leakage/multi-seed/drift gates), `market-intel` & `research-agents` ([007](../007-long-term-investing-and-agents/design.md), immutable point-in-time `ContextSnapshot` feeds for FinBERT/TSFM/LLM), `execution` ([003](../003-strategy-backtest-live/design.md), unified `SignalEnginePort` consumption under immutable `Mandate` and `HALT`)
- **Depends on:** [003](../003-strategy-backtest-live/design.md), [006](../006-ml-strategy-lab/design.md), [007](../007-long-term-investing-and-agents/design.md), [010](../010-backtest-rigor-and-trade-inspector/design.md)
- **Related specs:** [004](../004-ai-journal/design.md) (`EvidenceStore` & numeric grounding), [008](../008-ai-experimentation-lab/design.md) (`trading-ai-lab` sandbox & graduation), [012](../012-history-strategy-draft-and-replay/design.md) (history-to-strategy draft)

## 1. Intent

Move the platform beyond static rule-based strategies ([003](../003-strategy-backtest-live/design.md), [010](../010-backtest-rigor-and-trade-inspector/design.md)) and single-paradigm LightGBM meta-labeling ([006](../006-ml-strategy-lab/design.md)) to support **Classical ML, Deep Learning, Reinforcement Learning, Generative AI / Time-Series Foundation Models, and Composable Hybrid Strategies**—while hard-coding the empirical validation safeguards proven necessary by our own RL/ML experiments:
- Severe train-set memorization (`+18,867%` train vs `-52 pp` vs Buy-and-Hold in test).
- Validation selection bias when picking a single lucky seed/checkpoint (`max` of 12 runs).
- Commission and turnover erosion (`31+ pp` lost at `0.10%` fee across 193 trades; negative returns at `>= 0.50%`).
- Regime non-stationarity across chronological splits (feature z-score shifts such as volatility dropping to `-0.77` / `-0.61` z-score).
- Lookahead and temporal leakage across features, scalers, and external context.

This spec builds directly on [010](../010-backtest-rigor-and-trade-inspector/design.md) (`Decimal` risk sizing, pessimistic SL-before-TP intrabar tie-breaks, UTC sessions, spread/swap accounting, single `is_oos_split`, and lazy trade inspection) without redefining it.

## 2. Goals, non-goals, anti-goals

**Goals — Pillar A: Empirical Backtest Rigor (extending `backtester` from `010`)**
1. **Deterministic OHLCV Integrity Gate (`OhlcvIntegrityValidator`):** verify strict monotonic UTC timestamps, zero duplicate bars, expected calendar/session gap audit, `Low <= min(Open, Close) <= max(Open, Close) <= High`, positive prices/valid volumes, and causal-only missing-bar policy (`ffill` or explicit gap flag, never backward fill). Emit a `DataIntegrityReport` on every backtest run and training snapshot.
2. **Automated Baseline Benchmark Suite (`BenchmarkSuite`):** compare every strategy apples-to-apples against **Buy-and-Hold** (with identical entry/exit transaction costs) and **Random Policy Monte Carlo** (`N=200` deterministic seeds, configurable `50..500`), reporting `p05`/`median`/`p95` equity bands, `p_random_beats_bh`, `skill_percentile`, `exposure_pct`, and `turnover_per_30d`.
3. **Transaction-Cost & Friction Sensitivity Sweep (`CostSensitivityReport`):** stress-test every run across friction multipliers (`0x`, `1.0x`, `1.5x`, `2.0x`, `3.0x` of base spread + commission + slippage, or explicit bps grid), computing `cost_drag_pp` and `breakeven_friction_multiplier`.
4. **Multi-Period Stability & Overfitting Audit (`PeriodStabilityReport`):** support 3-way chronological `Train / Validation / Test` and Purged & Embargoed Walk-Forward folds with side-by-side metrics (`return_pct`, `delta_vs_bh_pp`, `sharpe`, `max_drawdown_pct`, `n_trades`, `exposure_pct`), `overfitting_ratio`, `effective_trials_count` / **Deflated Sharpe Ratio (DSR)**, and optional **Block Bootstrap** confidence intervals.

**Goals — Pillar B: Multi-Paradigm Training & Composable Hybrid Strategies**
5. **Unified Multi-Paradigm Training Contract (`ml-lab`):** pluggable `ModelTrainerPort` supporting:
   - `classical_ml`: `LightGBM`, `XGBoost`, `CatBoost`, `scikit-learn` (meta-labeling, regime classification, probability calibration; ONNX `zipmap=False`).
   - `deep_learning`: causal sequence PyTorch models (`TCN`, `LSTM/GRU`, `1D-CNN`, `PatchTST` / lightweight Transformer) over rolling windows `[t-W+1..t]`, exported to ONNX with `onnxruntime` numerical parity (`max_abs_diff < 1e-5`).
   - `rl_policy`: Double/Dueling DQN and PPO with Huber loss, gradient norm clipping, replay buffer/target network, random-start episode windows, and cost-inclusive risk-adjusted reward (`log_return - lambda_dd * dd_penalty - lambda_turn * turnover_penalty`). Default production role: **position sizing, capital allocation, or dynamic exit/trailing control** over a primary signal; raw end-to-end directional RL (`BUY/SELL/HOLD`) restricted to an `experimental_sandbox` tier with strict anti-overfit gates.
   - `tsfm_context` & `genai_context`: Tier 1 batch quantitative features (`ProsusAI/finBERT` sentiment, `Chronos`/`TimesFM` Apache-2.0 volatility/quantile forecasts) + Tier 2 structured `EvidenceStore`-grounded LLM regime/catalyst veto (`{regime_tag, risk_multiplier, veto, rationale, evidence_refs}`) on macro/D1/H4 cadences, persisted as immutable **point-in-time `ContextSnapshot`** records (`published_at <= bar[k-1].close_time`).
6. **Composable `HybridStrategySpec` (`strategies`):** typed 4-slot pipeline (`Slot A: Primary Signal` → `Slot B: Meta-Filter / Regime / GenAI Veto` → `Slot C: Sizer / Exit Controller` → `Slot D: Non-Bypassable Risk Envelope`) supporting three fusion modes (`hierarchical_gate`, `weighted_ensemble` with calibrated disagreement abstention, `regime_router`) plus an explicit **degraded fallback policy** (`flat | primary_rule_only | reduced_size`) whenever `do_predict=False` or external context is stale.
7. **Hard-Coded Training Quality & Interpretability Gates (`ml-lab`):**
   - Automated **Truncation Anti-Leakage Gate** (`features(full_series)[T] == features(series[:T])[T]` within `1e-6`), train-only scaler fitting, and fixed non-learned outlier clipping (`clip(-5, 5)`).
   - **Multi-Seed Evaluation Protocol** (`K >= 3` seeds; select by `mean - alpha * std`, never single-seed max).
   - **Feature Drift & Regime Shift Audit** (z-score mean/std shift + PSI / `DI_threshold` across `Train → Val → Test` and live inference).
   - **Action-Conditioned Feature Profiling** (mean input z-score table grouped by emitted action `BUY / SELL / HOLD / VETO`) alongside SHAP (`006`).
   - **Hard Promotion Gates** before any ML/DL/RL/Hybrid strategy can advance to `paper` or `live` (`003`).

**Non-goals**
- Tick-level HFT / microsecond LLM or PyTorch inference inside MQL5 tick loops.
- Allowing live LLM API calls during historical backtests (causes temporal lookahead contamination and non-reproducibility).
- Auto-promoting unverified sandbox experiments directly to live trading or bypassing [003](../003-strategy-backtest-live/design.md) `Mandate` / `KillSwitch`.
- Executing freeform untrusted user Python outside isolated Docker sandboxes ([008](../008-ai-experimentation-lab/design.md)).

**Anti-goals**
- Selecting a model from a single lucky seed or single validation peak without reporting `effective_trials_count` / selection bias.
- Evaluating any strategy in isolation without Buy-and-Hold, Random Monte Carlo band, and `>= 1.5x` friction stress.
- Calling a live LLM with post-event knowledge on historical bars (LLM temporal leakage) or letting LLMs compute position sizes or PnL in prose.
- Running different inference/fusion code paths between `backtester`, `paper`, and `live`.
- Importing GPL/AGPL/Commons-Clause libraries into production microservices.

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `adapters → application → domain`. Domain and application layers never import FastAPI, Motor, PyMongo, PyTorch, or HTTP clients directly; all external training, inference, and context lookups go through `Protocol` ports.
- **Database ownership:** Each service owns `<service>_db`; cross-service calls (`backtester ↔ strategies ↔ ml-lab ↔ market-intel/research-agents`) use HTTP APIs only, never direct foreign DB reads.
- **Multi-tenancy (`.agents/rules/security.md`):** Every benchmark, training job, model artifact, context snapshot (unless `scope="system"`), and hybrid strategy carries `user_id`; cross-tenant queries return `404 NOT_FOUND`.
- **Financial precision (`010`):** `backtester` and `execution` keep all position sizing, PnL, commissions, swaps, and equity reconciliation in `Decimal`.
- **Real data only:** No synthetic or random candles in backtests or training; random Monte Carlo benchmarks evaluate random *policies* over *real* historical candles.
- **Numeric grounding & untrusted text (`004`, `007`):** Any GenAI/LLM narrative or regime veto passes `<untrusted_external_text>` isolation and `audit_narrative_numeric_grounding` against `EvidenceStore`.
- **Unified `advance()` / `SignalEnginePort` parity:** `backtester`, `paper`, and `live` execute the exact same `HybridStrategySpec` fusion logic bar-by-bar (`bar[k-1]` closed-bar causality).
- **SaaS-safe licenses & English-only contracts:** Permissive/SaaS-safe libraries only (`MIT`, `Apache-2.0`, `BSD-3-Clause`, dynamic `LGPL-3.0`); all code, DTOs, logs, and API errors in English.

## 4. Research

| Candidate | License | Fit & Role | Verdict |
|---|---|---|---|
| `LightGBM` / `XGBoost` / `CatBoost` / `scikit-learn` | `MIT` / `Apache-2.0` / `Apache-2.0` / `BSD-3-Clause` | Tabular meta-labeling, regime classification, probability calibration, `skl2onnx` (`zipmap=False`) | **Adopted** (`classical_ml`) |
| `PyTorch` + `ONNX` / `onnxruntime` | `BSD-3-Clause` / `Apache-2.0` / `MIT` | Sequence DL (`TCN`, `LSTM/GRU`, `PatchTST`) and clean-room RL exported to verified ONNX | **Adopted in `ml-lab` worker** |
| `DLR-RM/stable-baselines3` vs clean-room PyTorch Double/Dueling DQN & PPO | `MIT` | RL position sizing and dynamic exit control | **Candidate / clean-room preferred** for compact ONNX export & full reward/seed control |
| `amazon-science/chronos-forecasting` & `google-research/timesfm` | `Apache-2.0` | Batch Time-Series Foundation Model probabilistic quantile/volatility context | **Candidate batch worker** (`tsfm_context`) |
| `ProsusAI/finBERT` & `LangGraph` | `Apache-2.0` / `MIT` | Tier 1 quantitative sentiment & Tier 2 grounded catalyst/regime veto | **Adopted via `007`** (`genai_context`) |
| `RiskLabAI` / López de Prado DSR & Purged Walk-Forward | `BSD-3-Clause` | Anti-leakage cross-validation, Deflated Sharpe Ratio, selection-bias control | **Adopted** |
| `freqtrade` (`GPL-3.0`), `backtesting.py` (`AGPL-3.0`), `vectorbt` (`Commons Clause`), `Kronos` (`finetune_csv` leakage bug) | Copyleft / Commercial-restricted / PoC | Reference ideas only | **Quarantined in `trading-ai-lab` (`008`) only** |

## 5. Approaches

1. **Composable 4-Slot `HybridStrategySpec` in `strategies` + Multi-Paradigm Worker in `ml-lab` + Point-in-Time `ContextSnapshot` from `007` + Unified `BenchmarkSuite` in `backtester` (Chosen):**
   - *Pros:* Keeps heavy ML/DL/TSFM dependencies isolated inside `ml-lab` and `market-intel` workers while `backtester` and `execution` remain fast, deterministic, and lightweight via `SignalEnginePort` / `ContextSnapshotPort`. Enforces backtest/paper/live parity and guarantees `Mandate`/`HALT` cannot be bypassed.
   - *Cons:* Requires versioned HTTP/artifact contracts across `strategies`, `ml-lab`, `backtester`, and `007`.
2. **End-to-end monolithic Deep RL or LLM agent replacing rule-based strategies:**
   - *Rejected:* Empirically shown to overfit train regimes (`+18,867%` train vs `-52 pp` vs Buy-and-Hold in test), suffer severe commission drag from high turnover, lack explainability, and fail live latency/determinism budgets.
3. **Embed PyTorch and LLM SDKs directly inside `backtester` and `execution`:**
   - *Rejected:* Bloats core service images, violates hexagonal dependency boundaries, and creates high risk of live-API temporal leakage during historical simulation.

## 6. Design

### 6.1 Empirical Backtest Rigor (`backtester`, `backtester_db`)

Extends `POST /api/v1/backtester/runs` (`003`/`010`) with optional configuration blocks:
- `benchmark_config`: `{ include_buy_and_hold: true, random_trials: 200, random_seed_base: 1000 }`
- `cost_sweep_multipliers`: `list[Decimal]` (default `[Decimal("0"), Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), Decimal("3.0")]`)
- `stability_mode`: `Literal["single", "is_oos_split", "train_val_test", "walk_forward"]` plus optional `bootstrap_blocks: int`

Domain artifacts persisted per `run_id` (all filtered by `user_id`):
- **`DataIntegrityReport`:** `bars_count`, `start_utc`, `end_utc`, `is_strictly_monotonic`, `duplicate_timestamps_count`, `missing_calendar_bars_count`, `ohlc_invariant_valid`, `non_positive_price_or_volume_count`, `missing_fill_policy` (`"none" | "ffill"`), `passed: bool`.
- **`BenchmarkSuite`:**
  - `buy_and_hold`: `{ final_balance, return_pct, max_drawdown_pct, sharpe_ratio, exposure_pct, n_trades }` (with identical commission/slippage applied).
  - `random_monte_carlo`: `{ trials_count, mean_return_pct, median_return_pct, p05_equity_curve, median_equity_curve, p95_equity_curve, p_random_beats_bh, strategy_skill_percentile }`.
  - `strategy_exposure_pct`, `turnover_per_30d`, `delta_vs_bh_pp`.
- **`CostSensitivityReport`:** `points: list[{ multiplier, effective_commission_bps, effective_spread_pips, return_pct, net_pnl_usd, sharpe_ratio, n_trades, cost_drag_pp }]`, `cost_drag_pp_at_1x`, `breakeven_friction_multiplier`.
- **`PeriodStabilityReport`:** `mode`, `periods` (`train`, `validation`, `test`, or `walk_forward_folds[]` each with `return_pct`, `bh_return_pct`, `delta_vs_bh_pp`, `sharpe_ratio`, `max_drawdown_pct`, `n_trades`, `exposure_pct`), `overfitting_ratio` (`train_sharpe / oos_sharpe` or return gap), `effective_trials_count`, `deflated_sharpe_ratio`, `bootstrap_ci_95`.

Endpoints (`trading_shared` `ok(...)` envelope):
- `GET /api/v1/backtester/runs/{run_id}/benchmarks`
- `GET /api/v1/backtester/runs/{run_id}/cost-sensitivity`

### 6.2 Multi-Paradigm Model Registry & Training Gates (`ml-lab`, `ml_lab_db`)

Extends [006](../006-ml-strategy-lab/design.md) from LightGBM-only to a unified multi-paradigm contract:
- `ModelParadigm = Literal["classical_ml", "deep_learning", "rl_policy", "tsfm_context"]`
- `ModelRole = Literal["primary_signal", "meta_filter", "regime_classifier", "position_sizer", "exit_controller", "volatility_context"]`
- **`TrainingJobSpec`:**
  - `paradigm`, `role`, `symbol`, `timeframe`, `feature_spec`, `window_length` (`1` for tabular, `W >= 2` for sequence DL), `split_config` (`train_val_test` or `purged_walk_forward` + `embargo_bars`).
  - `seeds: list[int]` (minimum `3` seeds for selection; `K >= 3`).
  - `selection_criterion`: `"mean_minus_k_std"` (with `k_std >= 0.5`; single-seed cherry-picking forbidden for promotion).
  - `scaler_policy`: `"train_only_standard"` + `clip_bounds: tuple[float, float] = (-5.0, 5.0)`.
  - `reward_spec` (required when `paradigm == "rl_policy"`): `base_reward = "net_log_return"`, `transaction_cost_included: true`, `drawdown_penalty_lambda`, `turnover_penalty_lambda`, `random_start_episode_bars`.
  - `onnx_export_required: bool` (mandatory `true` for `classical_ml`, `deep_learning`, and production `rl_policy` sizers/exits).
- **`TrainingGateReport`:**
  - `truncation_anti_leakage_passed: bool` (computes features on full vs `series[:T]` at `>= 3` sample timestamps; requires `max_diff <= 1e-6`).
  - `seed_summary`: `{ seeds_count, val_metric_mean, val_metric_std, val_metric_min, val_metric_max, effective_trials_count, selected_checkpoint_episode }`.
  - `period_comparison`: Train / Val / Test metrics matrix (`return_pct`, `bh_return_pct`, `sharpe`, `mdd_pct`, `n_trades`).
  - `feature_drift_report`: per-feature z-score mean/std shift (`train_vs_val`, `train_vs_test`), `psi_max`, and calibrated `di_threshold`.
  - `action_feature_profile`: mean feature z-score vector grouped by emitted action (`BUY`, `SELL`, `HOLD`, `VETO`, or size quantile) alongside cross-fold SHAP stability.
  - `onnx_max_abs_diff`: parity error between source framework (`sklearn`/`PyTorch`) and `onnxruntime`.
  - `promotion_eligible: bool`, `blocking_reasons: list[str]`.

Ports & Endpoints:
- Ports: `ModelTrainerPort`, `LeakageVerifierPort`, `DriftMonitorPort`, `OnnxExporterPort`, `InferencePort`.
- Endpoints:
  - `POST /api/v1/ml-lab/training-jobs`
  - `GET /api/v1/ml-lab/training-jobs/{job_id}`
  - `GET /api/v1/ml-lab/models/{model_id}/diagnostics`

### 6.3 Point-in-Time GenAI & TSFM Context (`007` → `ContextSnapshotPort`)

- **`ContextSnapshot`** (produced asynchronously by `market-intel` / `research-agents` in [007](../007-long-term-investing-and-agents/design.md)):
  - `snapshot_id`, `user_id` (or `"system"`), `symbol`, `source_type` (`"finbert_sentiment" | "tsfm_quantiles" | "llm_regime_veto"`).
  - `published_at` (UTC), `valid_until` (UTC TTL), `regime_tag`, `risk_multiplier` (`Decimal` `0.00..1.00`), `veto: bool`, `quantiles` (`q10`, `q50`, `q90` optional), `evidence_refs: list[str]`, `grounding_passed: bool`.
- **Point-in-Time Replay Law:** during backtesting, `ContextSnapshotPort.get_active_snapshot(symbol, as_of=bar[k-1].close_time)` queries strictly `published_at <= as_of AND valid_until > as_of`. Live LLM calls are forbidden inside historical replay; missing or ungrounded snapshots trigger the strategy's `fallback_policy`.

### 6.4 Composable Hybrid Strategy Engine (`strategies`, `strategies_db`)

```text
Market Bars [:k-1] ──▶ Slot A: Primary Signal (Rule / ML / DL / History Draft 012)
                             │
                             ▼
                       Slot B: Meta-Filter / Regime / Point-in-Time GenAI Veto (006 / 007)
                             │  (apply fallback_policy if do_predict=False or snapshot stale)
                             ▼
                       Slot C: Position Sizer / Exit Controller (Decimal 010 / RL Sizer / Calibration)
                             │
                             ▼
                       Slot D: Non-Bypassable Risk Envelope (003 Mandate + HALT KillSwitch)
```

- **`HybridStrategySpec`:**
  - `strategy_id`, `user_id`, `version`, `name`, `fusion_mode` (`"hierarchical_gate" | "weighted_ensemble" | "regime_router"`).
  - `primary_slot`: `{ kind: "rule_preset" | "user_strategy" | "ml_model", ref_id }`.
  - `filter_slots`: `list[{ kind: "meta_labeler" | "regime_classifier" | "genai_context", ref_id, min_confidence, max_staleness_sec }]`.
  - `sizing_exit_slot`: `{ kind: "decimal_risk_010" | "rl_sizer" | "rl_exit", ref_id }`.
  - `ensemble_weights` & `disagreement_abstain_threshold` (when `fusion_mode == "weighted_ensemble"`).
  - `fallback_policy`: `Literal["flat", "primary_rule_only", "reduced_size"]`.
  - `promotion_policy`: `{ min_skill_percentile: 70, min_breakeven_cost_mult: 1.5, max_seed_cv: 0.35, require_anti_leakage_pass: true, allow_experimental_raw_rl: false }`.
- **Unified `SignalDecision` (`SignalEnginePort`):** `{ action: "BUY" | "SELL" | "HOLD" | "CLOSE", target_size_factor: Decimal, confidence: Decimal, do_predict: bool, component_outputs: dict, fallback_used: str | None, provenance_hash: str }`.
- **Endpoints:**
  - `POST /api/v1/strategies/hybrids`
  - `POST /api/v1/strategies/hybrids/{strategy_id}/validate-graph`
  - `POST /api/v1/strategies/hybrids/{strategy_id}/promotion-check`

### 6.5 Security, Multi-Tenancy & Data Indexes

- Collections (`backtester_db.backtest_benchmarks`, `ml_lab_db.training_jobs`, `ml_lab_db.ml_models`, `intel_db.context_snapshots`, `strategies_db.hybrid_strategies`) are indexed by `(user_id, created_at desc)` and unique entity IDs.
- Model serialization uses **ONNX / `safetensors` / `json`** only; arbitrary `pickle` deserialization is prohibited (or restricted to `RestrictedUnpickler` for internal scikit-learn pipelines verified by SHA-256).
- Promotions from `sandbox` → `paper` → `live` emit immutable `audit_events` ([009](../009-observability-and-audit-trail/design.md)) recording `model_id`, `strategy_id`, `promotion_eligible`, and `request_id`.

## 7. Open questions

1. **First end-to-end hybrid blueprint after `006` lands:** Start with `Rule Preset (010) + LightGBM Meta-Labeler (006) + FinBERT/LLM Macro Veto (007)` or `TCN/PatchTST Regime Classifier + Rule Router`? *(Recommended default: `Rule Preset + LightGBM Meta-Labeler + Point-in-Time GenAI Veto` first, because it delivers immediate value on tabular + text signals before GPU sequence training.)*
2. **Default promotion gate thresholds:** Confirm default floors (`skill_percentile >= 70`, `breakeven_friction_multiplier >= 1.5`, `seeds >= 3`, `truncation_anti_leakage = mandatory`). *(Recommended default: keep these floors strict for `live`, configurable with warnings for `paper`.)*
3. **Compute topology for PyTorch DL/RL & TSFM workers:** Run CPU-only `ml-lab` worker locally on Windows dev with an optional GPU Docker profile (`--profile gpu`) for cloud training? *(Recommended default: CPU-first dev profile + optional GPU worker profile.)*
4. **Raw directional RL visibility:** Hide end-to-end directional RL (`BUY/SELL/HOLD`) behind an explicit `experimental_sandbox` flag in UI so users cannot confuse academic/exploratory RL policies with production-ready alpha? *(Recommended default: yes, gated behind `experimental_sandbox`.)*

## 8. Done when

1. `OhlcvIntegrityValidator` blocks corrupt/non-monotonic/lookahead-filled OHLCV series and attaches `DataIntegrityReport` to every backtest and training dataset.
2. Every backtest run produces `BenchmarkSuite` (Buy-and-Hold + `N=200` Random Monte Carlo P5–P95 band + `skill_percentile` + `exposure_pct`) and `CostSensitivityReport` (`0x..3x`, `breakeven_friction_multiplier`) reconcilable in `Decimal`.
3. `PeriodStabilityReport` computes `Train / Val / Test` and Walk-Forward fold comparisons alongside `effective_trials_count` / Deflated Sharpe Ratio.
4. `ml-lab` enforces the truncation anti-leakage unit gate, train-only scaling + fixed clipping, multi-seed selection (`>= 3` seeds), Train/Val/Test feature drift audit, and action-conditioned feature profiling for `classical_ml`, `deep_learning`, and `rl_policy`.
5. `ContextSnapshotPort` replays `FinBERT`/`TSFM`/`LLM` context strictly with `published_at <= bar[k-1].close_time` (zero live LLM calls during backtests) and exercises `fallback_policy` on stale/missing snapshots.
6. `HybridStrategySpec` runs through the exact same `SignalEnginePort` / `advance()` path in `backtester` and `execution` (`paper`), respecting `003` `Mandate` and `HALT` and blocking promotion when any gate fails.
7. All `pytest` unit/architecture/no-fake-data/hygiene tests and `ruff` checks pass with zero GPL/AGPL/Commons-Clause dependencies.
