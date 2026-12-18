# 010 — Backtest Rigor & Lazy Trade Inspector (design)

- **Status:** done
- **Date:** 2026-12-17
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/010-backtest-inspector-ui/design.md`
- **Services touched:** `backtester`, `strategies`, `mt5` (read market candles via `MarketDataSource`)
- **Depends on:** [003](../003-strategy-backtest-live/design.md) (`strategies`, `backtester`), [001](../001-service-migration/design.md) (`mt5` real market candles)

## 1. Intent

Upgrade `backtester` from basic trade simulation to institutional-grade retail FX/CFD rigor—preventing subtle lookahead bias, floating-point accounting drift, and unrealistic zero-spread/zero-swap assumptions—while exposing a bounded, lazy on-demand trade chart context API so traders can visually inspect individual simulated trades without loading 50,000+ candles into the browser.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Unified `Decimal` risk & sizing model:** support `sl_mode` (`atr_multiple | pips`), `sl_atr_mult`, `sl_pips`, `tp_mode` (`rr_multiple | atr_multiple | pips`), `target_rr`, explicit `pip_size` on `SymbolSpec`, and risk-based position sizing (`fixed_lots | risk_pct_equity | risk_usd_fixed`) flooring to `lot_step` and skipping orders `< min_lot` (counted in `skipped_risk_too_small_count`).
- **Causality-safe trade management:** break-even (`be_trigger_r`, `be_offset_pips`) and monotonic trailing stop (`trail_mode: none | atr | r_multiple`) evaluated strictly *after* the pessimistic intrabar SL-before-TP exit check so zero intrabar path lookahead occurs.
- **Microstructure & rollover realism:** UTC session entry window (`session_start_utc`, `session_end_utc`), spread guards (`max_spread_pips`, `max_spread_to_sl_ratio <= 0.15`, `spread_blocked_count`), and overnight swap/rollover accounting preserving `reconcile_backtest_accounting()`.
- **Risk-adjusted, OOS & empirical benchmark validation:** compute `avg_r`, `expectancy_r`, and `sqn`; enforce deterministic OHLCV integrity (`OhlcvIntegrityValidator` / `DataIntegrityReport`); compute automated baseline benchmarks (`BenchmarkSuite`: Buy-and-Hold with matching fees + Random Policy Monte Carlo `N=200` P5–P95 band, `skill_percentile`, `exposure_pct`, `turnover_per_30d`); run transaction-cost sensitivity sweeps (`CostSensitivityReport`: `0x / 1.0x / 1.5x / 2.0x / 3.0x` friction multipliers and `breakeven_friction_multiplier`); and support chronological `is_oos_split`, `train_val_test`, and `walk_forward` period stability with `overfitting_ratio`, `effective_trials_count` / Deflated Sharpe Ratio (DSR), and optional Block Bootstrap CI (`PeriodStabilityReport`).
- **Curated strategy presets:** provide `ema_atr_trend` (trend), `rsi_mean_reversion` (range), and new `london_ny_breakout_rr` (London/NY session box breakout with `2.5R` target) with market-regime metadata.
- **Lazy trade chart context:** `GET /api/v1/backtester/runs/{run_id}/trades/{trade_number}/context` capped at `200` bars total (two-anchor truncation for long swing trades) plus deterministic `representative_picks` (`winning_tp`, `losing_sl`, `signal_close` chosen by median PnL).

**Non-goals**
- Tick-level L2 order-book replay or variable intrabar spread ticks when only OHLCV bars exist.
- Multi-symbol portfolio margining across correlated open positions in v1.
- Storing duplicate full historical OHLCV datasets inside `backtester_db` for every run.
- Modifying live `execution` order routing or `Mandate` rules ([003](../003-strategy-backtest-live/design.md)).

**Anti-goals**
- Updating break-even or trailing stops using bar `high`/`low` *before* checking whether the prior SL was hit on the same bar (intrabar path lookahead).
- Using `float` arithmetic for lot sizing, swaps, or equity reconciliation, breaking `reconcile_backtest_accounting()`.
- Returning 50k+ candles in `GET /runs/{run_id}` or single-trade endpoints.
- Evaluating any strategy in isolation without Buy-and-Hold baseline, Random Policy Monte Carlo band, or `>= 1.5x` friction sensitivity stress.
- Returning `403` instead of `404` when a user requests another tenant's `run_id`.

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `backtester/domain/` uses `stdlib`, `dataclasses`, `decimal`, and `datetime` only. Candle fetching uses `MarketDataSource` `Protocol` in `application/ports/`.
- **Multi-tenancy (`.agents/rules/security.md`):** Every `BacktestRun` and `BacktestTrade` carries `user_id`; cross-tenant queries return `404`.
- **Real data only:** All candles come from real broker/market feeds (`mt5` / `MarketDataSource`), never synthetic or random bars.
- **API contracts (`.agents/rules/api-contracts.md`):** Envelopes use `trading_shared` `ok(...)` / `AppError`, `snake_case` fields, ISO-8601 UTC `Z` timestamps, USD rounded to 2 decimals, FX prices 4–5 decimals (crypto up to 8).
- **SaaS-safe licenses:** Zero GPL/AGPL/Commons-Clause dependencies (`backtesting.py` / `vectorbt` concepts are clean-room only).

## 4. Research

| Candidate / Reference | License | Pattern / Fit | Verdict |
|---|---|---|---|
| `kernc/backtesting.py` | AGPL-3.0 | Causal `[:i+1]` slicing & pessimistic SL-before-TP intrabar tie-break | **Clean-room pattern only** (AGPL rejected for SaaS) |
| `ranaroussi/quantstats` | Apache-2.0 | R-multiple / expectancy / drawdown conventions | **Adopted** for metric definitions |
| `RiskLabAI/RiskLabAI.py` | BSD-3-Clause | Deflated Sharpe Ratio (DSR), selection-bias & purged walk-forward conventions | **Adopted** for `PeriodStabilityReport` |
| `nautechsystems/nautilus_trader` | LGPL-3.0 | Explicit `SymbolSpec` (`pip_size`, `lot_step`, `min_lot`) | **Pattern reference** for `Decimal` instrument specs |

## 5. Approaches

1. **Lazy two-anchor window slicing on demand + precomputed `representative_picks` on `BacktestRun` (Chosen):**
   - *Pros:* Keeps `BacktestRun` documents compact, bounds HTTP payloads to `<= 200` bars, eliminates upfront 50k-bar transfers, and avoids duplicating candle history per run.
   - *Cons:* Opening a trade chart requires a secondary `GET .../context` request to `MarketDataSource` (mitigated by fast indexed candle range reads and deterministic `representative_picks`).
2. **Embed full candle windows per trade inside `BacktestRun`:**
   - *Pros:* Single-DB read on inspect.
   - *Cons:* Violates MongoDB 16 MB document bounds on high-frequency runs and duplicates overlapping windows. *Rejected.*
3. **Send full run OHLCV array in `GET /runs/{run_id}` and slice in browser:**
   - *Pros:* No secondary context endpoint.
   - *Cons:* Slow initial load, browser memory bloat on 50k-bar runs. *Rejected.*

## 6. Design

### 6.1 Domain Model (`Decimal`-first)

- **`SymbolSpec`** (extended):
  - `symbol: str`, `pip_size: Decimal` (explicit, e.g. `0.0001` EURUSD, `0.01` USDJPY/XAUUSD per broker spec), `tick_size: Decimal`, `lot_step: Decimal`, `min_lot: Decimal`, `max_lot: Decimal`, `contract_size: Decimal`, `swap_long_per_lot_night: Decimal`, `swap_short_per_lot_night: Decimal`, `triple_swap_weekday: int` (default `2` = Wednesday UTC), `rollover_hour_utc: int` (default `21`).
- **`RiskConfig`:**
  - Stop-loss: `sl_mode: Literal["atr_multiple", "pips"]`, `sl_atr_mult: Decimal | None`, `sl_pips: Decimal | None`.
  - Take-profit: `tp_mode: Literal["rr_multiple", "atr_multiple", "pips"]`, `target_rr: Decimal | None`, `tp_atr_mult: Decimal | None`, `tp_pips: Decimal | None`.
  - Sizing: `sizing_mode: Literal["fixed_lots", "risk_pct_equity", "risk_usd_fixed"]`, `fixed_lots: Decimal | None`, `risk_pct: Decimal | None`, `risk_usd: Decimal | None`.
  - Management: `be_trigger_r: Decimal | None`, `be_offset_pips: Decimal = Decimal("0")`, `trail_mode: Literal["none", "atr", "r_multiple"]`, `trail_atr_mult: Decimal | None`, `trail_r_mult: Decimal | None`.
- **`ExecutionGuards`:**
  - `session_start_utc: int | None` (`0..23`), `session_end_utc: int | None` (`0..23`, supports wrap-around e.g. `22..06`).
  - `max_spread_pips: Decimal | None`.
  - `max_spread_to_sl_ratio: Decimal = Decimal("0.15")` (default `0.15`, schema ceiling `0.25`; emits a run warning when `> 0.15`).
- **`ValidationConfig`:**
  - `validation_mode: Literal["single", "is_oos_split", "train_val_test", "walk_forward"] = "single"`, `oos_ratio: Decimal = Decimal("0.30")` (`0.10..0.50`), `val_ratio: Decimal = Decimal("0.15")` (for `train_val_test`), `walk_forward_folds: int = 4`, `embargo_bars: int = 24`, `missing_fill_policy: Literal["none", "ffill"] = "none"`.
  - `benchmark_config`: `{ include_buy_and_hold: bool = true, random_trials: int = 200 (50..500), random_seed_base: int = 1000 }`.
  - `cost_sweep_multipliers`: `list[Decimal]` (default `[Decimal("0"), Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), Decimal("3.0")]`).
  - `bootstrap_blocks: int | None = None` (optional Block Bootstrap confidence interval).
  - `effective_trials_count: int | None = None` (optional explicit trials count for Deflated Sharpe Ratio; defaults to engine-tracked trial count when `null`).

### 6.2 Strict Bar-Processing Causality & OHLCV Integrity (Zero Intrabar Lookahead)

Before bar simulation starts, **`OhlcvIntegrityValidator`** runs deterministically and persists `DataIntegrityReport` on the run (`bars_count`, `start_utc`, `end_utc`, `is_strictly_monotonic`, `duplicate_timestamps_count`, `missing_calendar_bars_count`, `ohlc_invariant_valid`, `non_positive_price_or_volume_count`, `missing_fill_policy: "none" | "ffill"`, `passed: bool`). Non-monotonic, duplicate, or invalid-OHLC series fail fast; any allowed gap fill uses strictly causal `ffill` (never backward fill).

For each closed bar `k` (after indicators use `[:k]`):

1. **Intrabar exit check first (pessimistic SL-before-TP):** evaluate open position against bar `k` `low`/`high` using the active `sl_price` and `tp_price` carried into bar `k`. If both SL and TP fall inside `[low, high]`, SL fills first.
2. **Rollover & monotonic trailing strictly after exit check (only if position remains open at close of bar `k`):**
   - Apply overnight swap if bar `k` crosses `rollover_hour_utc` (3x on `triple_swap_weekday`).
   - Evaluate `be_trigger_r` using bar `k` close/favorable excursion; move `sl_price` monotonically (only tighten toward profit, never widen) to `entry +/- be_offset_pips * pip_size`.
   - Evaluate `trail_mode` (`atr` or `r_multiple`) monotonically; updated `sl_price` takes effect starting on bar `k + 1`.
3. **New entry evaluation (closed bar `k`):**
   - Check UTC session window (`session_start_utc .. session_end_utc`).
   - Check spread guards (`spread_pips > max_spread_pips` or `spread_pips / sl_pips > max_spread_to_sl_ratio` → increment `spread_blocked_count` and skip).
   - Compute `lots` floored to `SymbolSpec.lot_step`; if `lots < min_lot`, increment `skipped_risk_too_small_count` and skip.
4. **Accounting invariant:** `reconcile_backtest_accounting()` verifies exact `Decimal` equality between `final_equity - initial_balance` and `sum(realized_gross_pnl) + sum(swap_usd) - sum(commission_usd)`.

### 6.3 Metrics, Period Stability, Empirical Benchmarks & Curated Presets

- **R-multiple metrics** (`initial_risk_usd > 0`): `r_multiple = net_pnl_usd / initial_risk_usd`; run summary exposes `avg_r`, `expectancy_r` (`win_rate * avg_win_r - loss_rate * abs(avg_loss_r)`), `sqn` (`sqrt(N) * mean(R) / std(R)` when `N >= 2` and `std(R) > 0`, else `null`), `total_swap_usd`, `skipped_risk_too_small_count`, and `spread_blocked_count`.
- **Period stability & IS/OOS splits (`PeriodStabilityReport`):**
  - `is_oos_split`: splits bar series into `[0 .. split_idx - 1]` (In-Sample), drops `embargo_bars`, and runs `[split_idx + embargo_bars .. end]` (Out-of-Sample) with fresh equity normalization on OOS (`is_metrics` vs `oos_metrics`).
  - `train_val_test` and `walk_forward`: computes side-by-side period/fold metrics (`return_pct`, `bh_return_pct`, `delta_vs_bh_pp`, `sharpe_ratio`, `max_drawdown_pct`, `n_trades`, `exposure_pct`), `overfitting_ratio`, `effective_trials_count`, **Deflated Sharpe Ratio (`deflated_sharpe_ratio`)**, and optional `bootstrap_ci_95`.
- **Automated Baseline Benchmark Suite (`BenchmarkSuite`):**
  - `buy_and_hold`: apples-to-apples simulation over the exact run window with identical entry/exit commissions and slippage (`final_balance`, `return_pct`, `max_drawdown_pct`, `sharpe_ratio`, `exposure_pct`, `n_trades`).
  - `random_monte_carlo`: `N` deterministic random policy seeds (`default 200`) over the real bar series, returning `mean_return_pct`, `median_return_pct`, `p05_equity_curve`, `median_equity_curve`, `p95_equity_curve`, `p_random_beats_bh`, and `strategy_skill_percentile`, plus `strategy_exposure_pct`, `turnover_per_30d`, and `delta_vs_bh_pp`.
- **Transaction-Cost & Friction Sensitivity (`CostSensitivityReport`):**
  - Re-evaluates the run across `cost_sweep_multipliers` (`points: list[{ multiplier, effective_commission_bps, effective_spread_pips, return_pct, net_pnl_usd, sharpe_ratio, n_trades, cost_drag_pp }]`), reporting `cost_drag_pp_at_1x` and `breakeven_friction_multiplier`.
- **Benchmark Endpoints (`ok(...)` envelope):**
  - `GET /api/v1/backtester/runs/{run_id}/benchmarks`
  - `GET /api/v1/backtester/runs/{run_id}/cost-sensitivity`
- **Curated presets (`strategies` service):**

| Preset ID | Market Regime | Core Logic | Default Risk / Target |
|---|---|---|---|
| `ema_atr_trend` | Trending | Fast/slow EMA crossover + trend filter + ATR volatility sizing | `sl_mode=atr_multiple`, `tp_mode=rr_multiple` (`2.0R`), optional ATR trail |
| `rsi_mean_reversion` | Range / Mean-Reverting | Oversold/overbought RSI extremes in low-ADX / flat-EMA regime | `sl_mode=atr_multiple`, `tp_mode=rr_multiple` (`1.5R`) |
| `london_ny_breakout_rr` | Session Volatility Breakout | Asian/pre-London range box high/low breakout during London/NY UTC hours | `sl_mode=pips` (box opposite/ATR cap), `tp_mode=rr_multiple`, `target_rr=2.5` (`2.5R`) |

### 6.4 Lazy Trade Chart Context & Representative Picks

- **`representative_picks` on `BacktestRun`:** deterministic trade numbers for up to 3 categories—`winning_tp` (exit `tp`), `losing_sl` (exit `sl`), and `signal_close` (exit `signal` / `end_of_test`)—each selected as the **median PnL** trade within that exit category (lower index on even count).
- **Endpoint:** `GET /api/v1/backtester/runs/{run_id}/trades/{trade_number}/context`
  - Query params: `bars_before: int = 60` (`1..120`), `bars_after: int = 30` (`1..80`).
  - **Hard cap `200` bars total:** if `bars_before + trade_duration_bars + bars_after <= 200`, return the contiguous slice (`window_truncated = false`). If it exceeds `200` bars (ultra-long swing trades), use **two-anchor truncation**: `[entry_idx - bars_before .. entry_idx + head_budget]` + `[exit_idx - tail_budget .. exit_idx + bars_after]` summing to `<= 200` bars, returning `window_truncated = true` and explicit `anchor_gap_bars`.
  - Response DTO (`ok(...)` envelope, `TradeChartContextOut`): `trade` (`trade_number`, `symbol`, `side`, `volume_lots`, `entry_time`, `exit_time`, `entry_price`, `exit_price`, `sl_price`, `initial_sl`, `final_sl`, `tp_price`, `be_triggered_at`, `initial_risk_usd`, `r_multiple`, `gross_pnl`, `commission`, `swap_usd`, `net_pnl`, `exit_reason`, `intra_bar_ambiguous`), `bars` (`time`, `open`, `high`, `low`, `close`, `volume`), `entry_bar_index`, `exit_bar_index`, `window_truncated`, `anchor_gap_bars`.

### 6.5 Data & Security (`backtester_db`)

- `backtest_runs`: indexed by `(user_id, created_at desc)`, `(user_id, strategy_id, created_at desc)`.
- `backtest_benchmarks`: indexed by `(user_id, run_id)` (unique) storing `DataIntegrityReport`, `BenchmarkSuite`, `CostSensitivityReport`, and `PeriodStabilityReport`.
- `backtest_trades`: indexed by `(user_id, run_id, trade_number)` (unique) and `(user_id, run_id, exit_reason, net_pnl_usd)`.
- All endpoints verify JWT `user_id` and return `404 NOT_FOUND` on unknown or cross-tenant `run_id` / `trade_number`.

### 6.6 Locked JSON API Contract (Backend `snake_case` ↔ Frontend `camelCase`)

All endpoints return `trading_shared.envelope.SuccessResponse[T]` (`ok(data, version, ...)`), with ISO-8601 UTC `Z` datetimes (`AwareDatetime` / `datetime` ↔ `string`). All existing Spec 003 fields remain 100% backward-compatible; every new Spec 010 request field is optional with backward-compatible defaults.

#### 1) `GET /api/v1/strategies/catalog` (`CatalogOut` → `items: TemplateOut[]` ↔ `StrategyTemplate[]`)

| Backend JSON (`TemplateOut`) | Type / Default / Nullable | Frontend TS (`StrategyTemplate`) | Notes |
|---|---|---|---|
| `key`, `name`, `description` | `str` (required) | `key`, `name`, `description`: `string` | Spec 003 |
| `default_params` | `dict[str, Any]` | `defaultParams`: `Record<string, number>` | Spec 003 |
| `param_schema` | `dict[str, Any]` | `paramSchema`: `Record<string, StrategyParamSpec>` | Spec 003 |
| `supported_timeframes` | `list[str]` | `supportedTimeframes`: `string[]` | Spec 003 |
| `market_regime` | `"trend" \| "range" \| "session_breakout"` | `marketRegime`: `'trend' \| 'range' \| 'session_breakout'` | New (010) |
| `recommended_risk_config` | `RiskConfigOut \| null` (dict matching `RiskConfigInput`) | `recommendedRiskConfig`: `RiskConfig \| null` | New (010) |

Curated presets locked for catalog:
- `ema_atr_trend`: `market_regime: "trend"`, `recommended_risk_config`: `sl_mode: "atr_multiple"`, `tp_mode: "rr_multiple"`, `target_rr: 2.0`
- `rsi_mean_reversion`: `market_regime: "range"`, `recommended_risk_config`: `sl_mode: "atr_multiple"`, `tp_mode: "rr_multiple"`, `target_rr: 1.5`
- `london_ny_breakout_rr`: `market_regime: "session_breakout"`, `recommended_risk_config`: `sl_mode: "pips"`, `tp_mode: "rr_multiple"`, `target_rr: 2.5`

#### 2) `POST /api/v1/backtester/runs` (`CreateBacktestRunIn` ↔ `CreateBacktestRunInput`)

Existing Spec 003 request fields preserved identically:
- `strategy_id` (`strategyId`: `string`), `strategy_version_id` (`strategyVersionId`: `string | null`, default `null`), `symbol` (`symbol`: `string`), `timeframe` (`timeframe`: `string`), `initial_balance` (`initialBalance`: `number > 0`), `spread_points` (`spreadPoints`: `number = 12`), `commission_per_lot` (`commissionPerLot`: `number = 7.00`), `slippage_points` (`slippagePoints`: `number = 2`), `start_date` (`startDate`: `string | null = null`), `end_date` (`endDate`: `string | null = null`), `run_sync` (`runSync`: `boolean = false`).

New Spec 010 optional top-level fields on `CreateBacktestRunIn` (all default `null` / omitted → backward-compatible defaults):
- `risk_config`: `RiskConfigIn | null = null` ↔ `riskConfig?: RiskConfig | null`
- `execution_guards`: `ExecutionGuardsIn | null = null` ↔ `executionGuards?: ExecutionGuards | null`
- `validation_config`: `ValidationConfigIn | null = null` ↔ `validationConfig?: ValidationConfig | null`
- `symbol_spec`: `SymbolSpecOverrideIn | null = null` ↔ `symbolSpec?: SymbolSpecOverride | null`

**`RiskConfig` (`RiskConfigIn` / `RiskConfigOut` ↔ `RiskConfig`):**

| Backend JSON (`snake_case`) | Type / Constraint / Default | Frontend TS (`camelCase`) |
|---|---|---|
| `sl_mode` | `"atr_multiple" \| "pips"` (default `"atr_multiple"`) | `slMode`: `'atr_multiple' \| 'pips'` |
| `sl_atr_mult` | `float \| null` (default `1.5` when `sl_mode="atr_multiple"`, else `null`) | `slAtrMult`: `number \| null` |
| `sl_pips` | `float \| null` (default `null`) | `slPips`: `number \| null` |
| `tp_mode` | `"rr_multiple" \| "atr_multiple" \| "pips"` (default `"rr_multiple"`) | `tpMode`: `'rr_multiple' \| 'atr_multiple' \| 'pips'` |
| `target_rr` | `float \| null` (default `2.0` when `tp_mode="rr_multiple"`, else `null`) | `targetRr`: `number \| null` |
| `tp_atr_mult` | `float \| null` (default `null`) | `tpAtrMult`: `number \| null` |
| `tp_pips` | `float \| null` (default `null`) | `tpPips`: `number \| null` |
| `sizing_mode` | `"fixed_lots" \| "risk_pct_equity" \| "risk_usd_fixed"` (default `"fixed_lots"`) | `sizingMode`: `'fixed_lots' \| 'risk_pct_equity' \| 'risk_usd_fixed'` |
| `fixed_lots` | `float \| null` (default `0.10` when `sizing_mode="fixed_lots"`, else `null`) | `fixedLots`: `number \| null` |
| `risk_pct` | `float \| null` (default `null`) | `riskPct`: `number \| null` |
| `risk_usd` | `float \| null` (default `null`) | `riskUsd`: `number \| null` |
| `be_trigger_r` | `float \| null` (default `null`) | `beTriggerR`: `number \| null` |
| `be_offset_pips` | `float` (`ge=0`, default `0`) | `beOffsetPips`: `number` |
| `trail_mode` | `"none" \| "atr" \| "r_multiple"` (default `"none"`) | `trailMode`: `'none' \| 'atr' \| 'r_multiple'` |
| `trail_atr_mult` | `float \| null` (default `null`) | `trailAtrMult`: `number \| null` |
| `trail_r_mult` | `float \| null` (default `null`) | `trailRMult`: `number \| null` |

**`ExecutionGuards` (`ExecutionGuardsIn` / `ExecutionGuardsOut` ↔ `ExecutionGuards`):**

| Backend JSON (`snake_case`) | Type / Constraint / Default | Frontend TS (`camelCase`) |
|---|---|---|
| `session_start_utc` | `int \| null` (`0..23`, default `null`) | `sessionStartUtc`: `number \| null` |
| `session_end_utc` | `int \| null` (`0..23`, default `null`) | `sessionEndUtc`: `number \| null` |
| `max_spread_pips` | `float \| null` (`gt=0`, default `null`) | `maxSpreadPips`: `number \| null` |
| `max_spread_to_sl_ratio` | `float` (`gt=0, le=0.25`, default `0.15`; emits run warning when `> 0.15`) | `maxSpreadToSlRatio`: `number` |

**`ValidationConfig` (`ValidationConfigIn` / `ValidationConfigOut` ↔ `ValidationConfig`):**

| Backend JSON (`snake_case`) | Type / Constraint / Default | Frontend TS (`camelCase`) |
|---|---|---|
| `validation_mode` | `"single" \| "is_oos_split" \| "train_val_test" \| "walk_forward"` (default `"single"`) | `validationMode`: `'single' \| 'is_oos_split' \| 'train_val_test' \| 'walk_forward'` |
| `oos_ratio` | `float` (`0.10..0.50`, default `0.30`) | `oosRatio`: `number` |
| `val_ratio` | `float` (`0.05..0.40`, default `0.15`) | `valRatio`: `number` |
| `walk_forward_folds` | `int` (`2..12`, default `4`) | `walkForwardFolds`: `number` |
| `embargo_bars` | `int` (`ge=0`, default `24`) | `embargoBars`: `number` |
| `missing_fill_policy` | `"none" \| "ffill"` (default `"none"`) | `missingFillPolicy`: `'none' \| 'ffill'` |
| `benchmark_config` | `{ include_buy_and_hold: bool = true, random_trials: int = 200, random_seed_base: int = 1000 }` | `benchmarkConfig`: `{ includeBuyAndHold: boolean, randomTrials: number, randomSeedBase: number }` |
| `cost_sweep_multipliers` | `list[float]` (default `[0, 1.0, 1.5, 2.0, 3.0]`) | `costSweepMultipliers`: `number[]` |
| `bootstrap_blocks` | `int \| null` (`ge=2`, default `null`) | `bootstrapBlocks`: `number \| null` |
| `effective_trials_count` | `int \| null` (`ge=1`, default `null`) | `effectiveTrialsCount`: `number \| null` |

**`SymbolSpecOverride` (`SymbolSpecOverrideIn` / `SymbolSpecOverrideOut` ↔ `SymbolSpecOverride`):**

| Backend JSON (`snake_case`) | Type / Constraint / Default | Frontend TS (`camelCase`) |
|---|---|---|
| `pip_size` | `float \| null` (`gt=0`, default `null`) | `pipSize`: `number \| null` |
| `tick_size` | `float \| null` (`gt=0`, default `null`) | `tickSize`: `number \| null` |
| `lot_step` | `float \| null` (`gt=0`, default `null`) | `lotStep`: `number \| null` |
| `min_lot` | `float \| null` (`gt=0`, default `null`) | `minLot`: `number \| null` |
| `max_lot` | `float \| null` (`gt=0`, default `null`) | `maxLot`: `number \| null` |
| `contract_size` | `float \| null` (`gt=0`, default `null`) | `contractSize`: `number \| null` |
| `swap_long_per_lot_night` | `float \| null` (default `null`) | `swapLongPerLotNight`: `number \| null` |
| `swap_short_per_lot_night` | `float \| null` (default `null`) | `swapShortPerLotNight`: `number \| null` |
| `triple_swap_weekday` | `int` (`0..6`, default `2`) | `tripleSwapWeekday`: `number` |
| `rollover_hour_utc` | `int` (`0..23`, default `21`) | `rolloverHourUtc`: `number` |

#### 3) `GET /api/v1/backtester/runs/{run_id}` (`RunEnvelope` → `run: BacktestRunDetailOut` ↔ `{ run: BacktestRunDetail }`) and `GET /api/v1/backtester/runs` (`Page[BacktestRunSummaryOut]` ↔ `PageResult<BacktestRunSummary>`)

- **`BacktestRunSummaryOut` ↔ `BacktestRunSummary`** (preserves all Spec 003 fields + adds):
  - `validation_mode`: `"single" | "is_oos_split" | "train_val_test" | "walk_forward"` (default `"single"`) ↔ `validationMode`
  - `warnings`: `list[str]` (default `[]`) ↔ `warnings`: `string[]`
  - `data_integrity_passed`: `bool | null` (default `null`) ↔ `dataIntegrityPassed`: `boolean | null`
  - `representative_picks`: `RepresentativePicksOut | null` (`{ winning_tp: int | null, losing_sl: int | null, signal_close: int | null }`, default `null`) ↔ `representativePicks`: `RepresentativePicks | null` (`{ winningTp: number | null, losingSl: number | null, signalClose: number | null }`)
- **`RiskMetricsOut` ↔ `RiskMetrics`** (preserves all Spec 003 fields + adds):
  - `avg_r`: `float | null` (default `null`) ↔ `avgR`: `number | null`
  - `expectancy_r`: `float | null` (default `null`) ↔ `expectancyR`: `number | null`
  - `sqn`: `float | null` (default `null`) ↔ `sqn`: `number | null`
  - `total_swap_usd`: `float` (default `0.0`) ↔ `totalSwapUsd`: `number`
  - `skipped_risk_too_small_count`: `int` (default `0`) ↔ `skippedRiskTooSmallCount`: `number`
  - `spread_blocked_count`: `int` (default `0`) ↔ `spreadBlockedCount`: `number`
  - `exposure_pct`: `float` (default `0.0`) ↔ `exposurePct`: `number`
  - `turnover_per_30d`: `float` (default `0.0`) ↔ `turnoverPer30d`: `number`
- **`BacktestRunDetailOut` ↔ `BacktestRunDetail`** (extends `BacktestRunSummaryOut` + `params` + `equity_curve` + adds):
  - `risk_config`: `RiskConfigOut | null` (default `null`) ↔ `riskConfig`: `RiskConfig | null`
  - `execution_guards`: `ExecutionGuardsOut | null` (default `null`) ↔ `executionGuards`: `ExecutionGuards | null`
  - `validation_config`: `ValidationConfigOut | null` (default `null`) ↔ `validationConfig`: `ValidationConfig | null`
  - `symbol_spec`: `SymbolSpecOverrideOut | null` (default `null`) ↔ `symbolSpec`: `SymbolSpecOverride | null`
  - `data_integrity`: `DataIntegrityReportOut | null` (default `null`) ↔ `dataIntegrity`: `DataIntegrityReport | null`
  - `is_metrics`: `RiskMetricsOut | null` (default `null`) ↔ `isMetrics`: `RiskMetrics | null`
  - `oos_metrics`: `RiskMetricsOut | null` (default `null`) ↔ `oosMetrics`: `RiskMetrics | null`

#### 4) `GET /api/v1/backtester/runs/{run_id}/trades` (`Page[SimulatedTradeOut]` ↔ `PageResult<BacktestTrade>`)

Preserves all Spec 003 `SimulatedTradeOut` fields (`trade_number`, `symbol`, `side`, `volume_lots`, `entry_time`, `entry_price`, `exit_time`, `exit_price`, `sl`, `tp`, `exit_reason`, `gross_pnl`, `commission`, `net_pnl`, `intra_bar_ambiguous`) + adds:
- `initial_sl`: `float | null` (default `null`) ↔ `initialSl`: `number | null`
- `final_sl`: `float | null` (default `null`) ↔ `finalSl`: `number | null`
- `initial_risk_usd`: `float | null` (default `null`) ↔ `initialRiskUsd`: `number | null`
- `r_multiple`: `float | null` (default `null`) ↔ `rMultiple`: `number | null`
- `swap_usd`: `float` (default `0.0`) ↔ `swapUsd`: `number`
- `be_triggered_at`: `datetime | null` (default `null`) ↔ `beTriggeredAt`: `string | null`

#### 5) `GET /api/v1/backtester/runs/{run_id}/benchmarks` (`RunBenchmarksOut` inside `ok(...)` ↔ `RunBenchmarks`)

- **`RunBenchmarksOut` ↔ `RunBenchmarks`:**
  - `run_id`: `str` ↔ `runId`: `string`
  - `data_integrity`: `DataIntegrityReportOut | null` ↔ `dataIntegrity`: `DataIntegrityReport | null`
  - `benchmark_suite`: `BenchmarkSuiteOut | null` ↔ `benchmarkSuite`: `BenchmarkSuite | null`
  - `period_stability`: `PeriodStabilityReportOut | null` ↔ `periodStability`: `PeriodStabilityReport | null`
- **`DataIntegrityReportOut` ↔ `DataIntegrityReport`:**
  - `bars_count`: `int` ↔ `barsCount`: `number`
  - `start_utc`: `datetime | null` ↔ `startUtc`: `string | null`
  - `end_utc`: `datetime | null` ↔ `endUtc`: `string | null`
  - `is_strictly_monotonic`: `bool` ↔ `isStrictlyMonotonic`: `boolean`
  - `duplicate_timestamps_count`: `int` ↔ `duplicateTimestampsCount`: `number`
  - `missing_calendar_bars_count`: `int` ↔ `missingCalendarBarsCount`: `number`
  - `ohlc_invariant_valid`: `bool` ↔ `ohlcInvariantValid`: `boolean`
  - `non_positive_price_or_volume_count`: `int` ↔ `nonPositivePriceOrVolumeCount`: `number`
  - `missing_fill_policy`: `"none" | "ffill"` ↔ `missingFillPolicy`: `'none' | 'ffill'`
  - `passed`: `bool` ↔ `passed`: `boolean`
- **`BenchmarkSuiteOut` ↔ `BenchmarkSuite`:**
  - `buy_and_hold` (`buyAndHold`): `{ final_balance: float, return_pct: float, max_drawdown_pct: float, sharpe_ratio: float, exposure_pct: float, n_trades: int }` ↔ `{ finalBalance: number, returnPct: number, maxDrawdownPct: number, sharpeRatio: number, exposurePct: number, nTrades: number }`
  - `random_monte_carlo` (`randomMonteCarlo`): `{ trials: int, mean_return_pct: float, median_return_pct: float, p_random_beats_bh: float, strategy_skill_percentile: float, p05_equity_curve: BenchmarkEquityPointOut[], median_equity_curve: BenchmarkEquityPointOut[], p95_equity_curve: BenchmarkEquityPointOut[] }` ↔ `{ trials: number, meanReturnPct: number, medianReturnPct: number, pRandomBeatsBh: number, strategySkillPercentile: number, p05EquityCurve: BenchmarkEquityPoint[], medianEquityCurve: BenchmarkEquityPoint[], p95EquityCurve: BenchmarkEquityPoint[] }` where each `BenchmarkEquityPoint` has `{ time: datetime, equity: float }` ↔ `{ time: string, equity: number }`
  - `strategy_exposure_pct` (`strategyExposurePct`): `float` ↔ `number`
  - `turnover_per_30d` (`turnoverPer30d`): `float` ↔ `number`
  - `delta_vs_bh_pp` (`deltaVsBhPp`): `float` ↔ `number`
- **`PeriodStabilityReportOut` ↔ `PeriodStabilityReport`:**
  - `validation_mode`: `"single" | "is_oos_split" | "train_val_test" | "walk_forward"` ↔ `validationMode`
  - `embargo_bars`: `int` ↔ `embargoBars`: `number`
  - `periods`: `list[PeriodMetricsOut]` ↔ `PeriodMetrics[]` where each item has `label` (`str` ↔ `string`), `start_utc` (`datetime` ↔ `string`), `end_utc` (`datetime` ↔ `string`), `bars_count` (`int` ↔ `number`), `return_pct` (`float` ↔ `number`), `bh_return_pct` (`float` ↔ `number`), `delta_vs_bh_pp` (`float` ↔ `number`), `sharpe_ratio` (`float` ↔ `number`), `max_drawdown_pct` (`float` ↔ `number`), `n_trades` (`int` ↔ `number`), `exposure_pct` (`float` ↔ `number`), `is_sharpe_ratio` (`float | null` ↔ `number | null`)
  - `overfitting_ratio`: `float | null` ↔ `overfittingRatio`: `number | null`
  - `effective_trials_count`: `int` ↔ `effectiveTrialsCount`: `number`
  - `deflated_sharpe_ratio`: `float | null` ↔ `deflatedSharpeRatio`: `number | null`
  - `bootstrap_ci_95`: `BootstrapCIOut | null` (`{ return_pct_low: float, return_pct_high: float, sharpe_low: float, sharpe_high: float, block_length: int, n_resamples: int }`) ↔ `bootstrapCi95`: `BootstrapCI | null` (`{ returnPctLow: number, returnPctHigh: number, sharpeLow: number, sharpeHigh: number, blockLength: number, nResamples: number }`)
  - `overfit_warning`: `bool` ↔ `overfitWarning`: `boolean`

#### 6) `GET /api/v1/backtester/runs/{run_id}/cost-sensitivity` (`RunCostSensitivityOut` inside `ok(...)` ↔ `RunCostSensitivity`)

- **`RunCostSensitivityOut` ↔ `RunCostSensitivity`:**
  - `run_id`: `str` ↔ `runId`: `string`
  - `cost_sensitivity`: `CostSensitivityReportOut | null` ↔ `costSensitivity`: `CostSensitivityReport | null`
- **`CostSensitivityReportOut` ↔ `CostSensitivityReport`:**
  - `points`: `list[CostSensitivityPointOut]` ↔ `CostSensitivityPoint[]` where each item has `multiplier` (`float` ↔ `number`), `effective_commission_bps` (`float` ↔ `number`), `effective_spread_pips` (`float` ↔ `number`), `return_pct` (`float` ↔ `number`), `net_pnl_usd` (`float` ↔ `number`), `sharpe_ratio` (`float` ↔ `number`), `n_trades` (`int` ↔ `number`), `cost_drag_pp` (`float` ↔ `number`)
  - `cost_drag_pp_at_1x`: `float` ↔ `costDragPpAt1x`: `number`
  - `breakeven_friction_multiplier`: `float | null` ↔ `breakevenFrictionMultiplier`: `number | null`

#### 7) `GET /api/v1/backtester/runs/{run_id}/trades/{trade_number}/context?bars_before=60&bars_after=30` (`TradeChartContextOut` inside `ok(...)` ↔ `TradeChartContext`)

- Query parameters: `bars_before: int = 60` (`1..120`), `bars_after: int = 30` (`1..80`).
- **`TradeChartContextOut` ↔ `TradeChartContext`:**
  - `trade`: `TradeContextSummaryOut` ↔ `trade`: `TradeContextSummary`
    - `trade_number` (`tradeNumber`: `number`), `symbol` (`symbol`: `string`), `side` (`side`: `string`), `volume_lots` (`volumeLots`: `number`), `entry_time` (`entryTime`: `string`), `exit_time` (`exitTime`: `string`), `entry_price` (`entryPrice`: `number`), `exit_price` (`exitPrice`: `number`), `sl_price` (`slPrice`: `number | null`), `initial_sl` (`initialSl`: `number | null`), `final_sl` (`finalSl`: `number | null`), `tp_price` (`tpPrice`: `number | null`), `be_triggered_at` (`beTriggeredAt`: `string | null`), `initial_risk_usd` (`initialRiskUsd`: `number | null`), `r_multiple` (`rMultiple`: `number | null`), `gross_pnl` (`grossPnl`: `number`), `commission` (`commission`: `number`), `swap_usd` (`swapUsd`: `number`), `net_pnl` (`netPnl`: `number`), `exit_reason` (`exitReason`: `string`), `intra_bar_ambiguous` (`intraBarAmbiguous`: `boolean`)
  - `bars`: `list[OhlcvBarOut]` ↔ `bars`: `OhlcvBar[]` (`{ time: datetime, open: float, high: float, low: float, close: float, volume: int }` ↔ `{ time: string, open: number, high: number, low: number, close: number, volume: number }`)
  - `entry_bar_index`: `int` ↔ `entryBarIndex`: `number`
  - `exit_bar_index`: `int` ↔ `exitBarIndex`: `number`
  - `window_truncated`: `bool` ↔ `windowTruncated`: `boolean`
  - `anchor_gap_bars`: `int` ↔ `anchorGapBars`: `number`

## 7. Decisions (recommended defaults locked 2026-12-17)

1. **Spread-to-SL hard ceiling:** Default `max_spread_to_sl_ratio = 0.15`; allow advanced users to opt up to an absolute schema ceiling of `0.25` with a visible warning badge.
2. **Swap rollover schedule:** Standardize on `21:00 UTC` rollover (NY 17:00 EST winter, configurable per broker/DST offset) with Wednesday `3x` swap convention in `SymbolSpec` defaults.
3. **Trade storage boundary:** Store `backtest_trades` in a dedicated MongoDB collection indexed by `(user_id, run_id, trade_number)` to keep `BacktestRun` documents well under the 16 MB BSON limit and enable indexed context/filter queries.

## 8. Done when

1. Unit tests prove zero intrabar lookahead: a bar that hits initial SL and also crosses `be_trigger_r` closes at initial SL, never at break-even or trailing SL.
2. Unit tests prove `reconcile_backtest_accounting()` holds to exact `Decimal` cent precision across swaps, commissions, partial/floored `lot_step` sizing, and skipped `< min_lot` / spread-blocked trades.
3. IS/OOS chronological split drops `embargo_bars` cleanly and computes independent `is_metrics` and `oos_metrics` (`avg_r`, `expectancy_r`, `sqn`).
4. `strategies` exposes `ema_atr_trend`, `rsi_mean_reversion`, and `london_ny_breakout_rr` (`2.5R` default) presets.
5. `OhlcvIntegrityValidator` blocks corrupt/non-monotonic/backward-filled OHLCV series and attaches `DataIntegrityReport` to every run.
6. `GET /api/v1/backtester/runs/{run_id}/benchmarks` and `GET .../cost-sensitivity` return `BenchmarkSuite` (Buy-and-Hold + `N=200` Random Monte Carlo `P5–P95`, `skill_percentile`, `exposure_pct`), `CostSensitivityReport` (`0x..3x`, `breakeven_friction_multiplier`), and `PeriodStabilityReport` (`train_val_test` / `walk_forward`, DSR) reconciled in `Decimal`.
7. `GET /api/v1/backtester/runs/{run_id}/trades/{trade_number}/context` returns `<= 200` bars, sets `window_truncated=true` with two-anchor slicing on ultra-long trades, returns `404` for other users' runs, and `representative_picks` deterministically selects median-PnL trades.
