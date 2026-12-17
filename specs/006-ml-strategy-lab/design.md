# 006 — Quantitative ML, Meta-Labeling & ONNX EA Pipeline (design)

- **Status:** draft
- **Date:** 2026-11-25
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/006-ml-lab-ui/design.md`
- **Services touched:** new `ml-lab` (async training worker + model registry + inference/export); `strategies`, `backtester`, `execution`, `mt5-bridge` / EA (`005`)
- **Depends on:** 002 (MT5 EA bridge & data), 003 (Strategy → Backtest → Paper → Live)

## 1. Intent

Enhance rule-based strategies from [003](../003-strategy-backtest-live/design.md) with rigorous,
non-black-box Machine Learning rather than naive "predict tomorrow's price" classifiers that fail
in live markets. Support:
1. **Meta-labeling & Triple-Barrier filtering** over primary strategy signals (deciding *whether* to take a signal and *how much* size to allocate).
2. **Leakage-free feature pipelines & rolling adaptive retraining** with out-of-distribution guardrails.
3. **Zero-DLL ONNX export** for low-latency native inference inside MQL5 EAs (`002`/`005`).
4. **Optional automated R&D discovery** (factor/model iteration DAG) and batch Time-Series Foundation Model stress testing inside `trading-ai-lab`.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Triple-Barrier & Meta-Labeling:** label historical primary signals using ATR-based TP/SL barriers and time horizons (discarding ambiguous intra-bar ties or resolving pessimistically), validated strictly with **Purged & Embargoed Walk-Forward Cross-Validation** (`RiskLabAI` / López de Prado methodology).
- **Leakage-proof feature contract (`DataHandlerLP` pattern from `qlib`):** enforce `fit()` (scalers/normalization) strictly on `[fit_start, fit_end]` (`DK_L`) while banning label-dependent filters in inference (`DK_I`), plus closed-bar causality (`[:i+1]`).
- **Async rolling retraining & drift guardrails (`FreqAI`-inspired clean-room design):** run retraining in isolated background workers (MongoDB `TaskManager` queue) without blocking live execution; publish versioned model artifacts with `do_predict`, `DI_threshold` (out-of-distribution rejection), and `expiration_hours` TTL.
- **Feature stability & microstructure filters:** cross-fold SHAP stability checks (`mean_shap / (std_shap + eps)`) and cost guards (`spread / SL_distance <= 0.15` for FX/CFDs).
- **Safe declarative formulas (if user-authored):** closed typed AST parser (`ast.parse(..., mode="eval")` whitelist / RPN builder) with zero raw `eval()`.
- **Dual deployment:** (a) Python `InferenceAdapter` inside `ml-lab` / `execution` (`003`), and (b) validated **ONNX artifact export** (`sklearn.pipeline.Pipeline` + `skl2onnx` with `zipmap=False` + `onnxruntime` parity test) embeddable as `#resource` (`OnnxCreateFromBuffer`) in MQL5 EAs (`005`).
- **Automated experiment lineage (`RD-Agent` pattern):** store `Hypothesis → Experiment → Feedback` as a `Trace` DAG in MongoDB (`ml_lab_db`) with correlation deduplication (`>= 0.99`) and SOTA tracking.

**Non-goals** — running heavy PyTorch/Transformer models (`Kronos`, `TimesFM`) inside MQL5 or tick-level live loops; executing untrusted user Python outside sandboxed Docker containers; importing GPL/unlicensed libraries (`freqtrade`, `alphagen`, `vectorbt`) into backend production code.

**Anti-goals** — lookahead leakage (normalizing across future bars, leaking test folds into Optuna/calibration, or reading unclosed candles); deploying `skl2onnx` `ZipMap` outputs incompatible with MQL5 tensor buffers; silent model degradation without `DI_threshold` / TTL expiry.

## 3. Constraints

- **License boundary:** `qlib` and `RD-Agent` are MIT; `freqtrade` (`FreqAI`) is GPL-3.0-only and `alphagen` has no license on disk — **only clean-room rewrites** of their patterns are allowed in `Trading-bot-backend`. Heavy/GPU TSFM experiments (`Kronos`, `TimesFM`) stay in `trading-ai-lab` (`008`) or isolated GPU batch workers.
- **No fake data:** training/backtesting uses real historical candles/executions only.
- **Hexagonal rule:** ML training workers, feature builders, and ONNX exporters sit behind ports (`ModelTrainer`, `FeaturePipeline`, `ArtifactExporter`) in `ml-lab`; `execution` (`003`) only sees an `InferencePort` returning `{signal, confidence, is_valid, reason}`.
- **Multi-tenant:** every dataset, experiment `Trace`, and trained artifact is partitioned by `user_id` (or marked `system` for platform presets).

## 4. Research

Full teardowns: `../trading-ai-lab/docs/repos/` and [`docs/integrations/README.md`](../../docs/integrations/README.md).

| Candidate | License | Key Reusable Pattern / Verdict |
|---|---|---|
| `microsoft/qlib` | MIT | `DataHandlerLP` (`DK_I` vs `DK_L`), `expression_parser.py` safe AST, MongoDB `TaskManager`, `RestrictedUnpickler`. **Do not embed globally**; adopt patterns & isolated components |
| `microsoft/RD-Agent` | MIT | `Trace` DAG, `LinearThompsonTwoArm` bandit, `CoSTEER`, `corr >= 0.99` deduplication, Docker `FBWorkspace` path-traversal guard. **Pattern reference for R&D loop** |
| `RiskLabAI/RiskLabAI.py` | BSD-3-Clause | Triple-Barrier, Meta-Labeling, Purged CV reference |
| `freqtrade` (`freqai/`) | GPL-3.0-only | Async daemon retraining, `DI_threshold` OOD guard, `do_predict`, `expiration_hours`, walk-forward parity. **Rejected as dependency; clean-room pattern only** |
| `Anaswar-ash/MT5-PY-AI-Tbot` | MIT | Python → ONNX → MQL5 `#resource` zero-DLL concept. **Do not copy PoC code** (has `ZipMap` and unclosed-tick bugs); adopt corrected `zipmap=False` + `Pipeline` workflow |
| `Ezee-Kits/FOREX-TRADING-BOT` | MIT | ATR triple-barrier, cross-fold SHAP stability, `spread/SL <= 0.15`, currency exposure limit. **Do not copy monolithic code** (has CV leakage) |
| `shiyu-coder/Kronos` | MIT code (HF weights separate) | OHLCV `BSQuantizer` for synthetic stress scenarios & volatility quantiles in batch lab; **avoid `finetune_csv` future-leakage bug** |
| `ICT-FinD-Lab/alphagen` | None on disk | Closed RPN AST (`ExpressionBuilder`) + `LinearAlphaPool` L1 redundancy penalty. **Clean-room inspiration only** |

## 5. Approaches

1. **Dedicated `ml-lab` hexagonal microservice + async worker (`ml_lab_db`)** exposing REST APIs to `strategies`/`backtester`/`execution` (`003`) and exporting versioned ONNX/LightGBM artifacts. Cleanly isolates ML dependencies (`lightgbm`, `scikit-learn`, `optuna`, `shap`, `skl2onnx`, `onnxruntime`) from `auth`/`journal`/`analytics`. **(Recommended)**
2. **Embed ML dependencies inside `strategies`/`backtester`.** Rejected: bloats core service images, mixes training queues with strategy/backtest state, and couples heavy ML pins (`numpy`/ONNX) across unrelated services.

## 6. Design (high-level sketch)

- **Services & ports (`ml-lab`, planned port `8009`, `ml_lab_db`):**
  - `domain/`: `DatasetWindow`, `FeatureSpec` (AST-validated), `TripleBarrierConfig`, `ExperimentTrace` (DAG parent/SOTA), `ModelArtifact` (`version`, `metrics`, `shap_stability`, `di_threshold`, `expires_at`, `onnx_sha256`), `PredictionResult` (`prob`, `size_factor`, `do_predict`, `rejection_reason`).
  - `application/ports/`: `CandleSource` (via `mt5` / `003` market data), `ExperimentRepository`, `ArtifactStore`, `TrainingQueue`, `OnnxExporter`.
  - `application/use_cases/`: `TrainMetaModel`, `EvaluateWalkForward`, `ExportOnnxModel`, `ScoreSignal` (with `DI_threshold` + TTL check), `RunAutoRDCycle` (phase 2).
- **ONNX ↔ MQL5 contract (fixes `MT5-PY-AI-Tbot` traps):**
  - Wrap scaler + classifier in `sklearn.pipeline.Pipeline`; export via `skl2onnx` with `zipmap=False` producing deterministic `float32[1, N]` / `float32[1, 2]` tensors; verify numerical parity in `onnxruntime` before marking artifact ready; MQL5 EA triggers inference only on closed bar (`Bars` / `iTime` change).

## 7. Open questions

- Target initial models: `LightGBM` meta-labeler + `Optuna`/`SHAP` first, before any deep learning / TSFM batch integrations?
- Artifact storage backend for `.onnx` / model weights: local volume / GridFS vs S3-compatible object storage?
- Which symbols/timeframes first (e.g. XAUUSD, EURUSD M15/H1 via MT5 history)?
- Whether user-facing strategy AST/formula editing ships in `003` v2 or `006` v1.

## 8. Done when

A user's primary strategy from `003` trains a LightGBM meta-labeler via Purged Walk-Forward CV on real
historical MT5 bars with zero leakage, improves out-of-sample risk-adjusted metrics in `backtester`,
enforces `DI_threshold` + `expiration_hours` in paper trading, and exports a verified `.onnx` bundle
that passes `onnxruntime` and MQL5 Strategy Tester closed-bar checks.
