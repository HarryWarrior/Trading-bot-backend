# 010 — Backtest Rigor & Lazy Trade Inspector (design)

- **Status:** draft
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
- **Risk-adjusted & OOS validation metrics:** compute `avg_r`, `expectancy_r`, and `sqn` alongside optional chronological IS/OOS splitting (`validation_mode: single | is_oos_split`, `oos_ratio`, `embargo_bars`, `is_metrics` vs `oos_metrics`).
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
  - `max_spread_to_sl_ratio: Decimal = Decimal("0.15")` (hard-capped `<= 0.15` by default).
- **`ValidationConfig`:**
  - `validation_mode: Literal["single", "is_oos_split"]`, `oos_ratio: Decimal = Decimal("0.30")` (`0.10..0.50`), `embargo_bars: int = 24`.

### 6.2 Strict Bar-Processing Causality (Zero Intrabar Lookahead)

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

### 6.3 Metrics, IS/OOS Split & Curated Presets

- **R-multiple metrics** (`initial_risk_usd > 0`): `r_multiple = net_pnl_usd / initial_risk_usd`; run summary exposes `avg_r`, `expectancy_r` (`win_rate * avg_win_r - loss_rate * abs(avg_loss_r)`), `sqn` (`sqrt(N) * mean(R) / std(R)` when `N >= 2` and `std(R) > 0`, else `null`), `total_swap_usd`, `skipped_risk_too_small_count`, and `spread_blocked_count`.
- **IS/OOS chronological split:** splits bar series into `[0 .. split_idx - 1]` (In-Sample), drops `embargo_bars` `[split_idx .. split_idx + embargo_bars - 1]` to prevent indicator/position bleed, and runs `[split_idx + embargo_bars .. end]` (Out-of-Sample), storing `is_metrics` and `oos_metrics` independently with fresh equity normalization on OOS.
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
  - Response DTO (`ok(...)` envelope): `trade` summary (`trade_number`, `side`, `entry_time`, `exit_time`, `entry_price`, `exit_price`, `sl_price`, `tp_price`, `be_triggered_at`, `r_multiple`, `net_pnl_usd`, `swap_usd`, `exit_reason`), `bars` (`time`, `open`, `high`, `low`, `close`, `volume`), `entry_bar_index`, `exit_bar_index`, `window_truncated`, `anchor_gap_bars`.

### 6.5 Data & Security (`backtester_db`)

- `backtest_runs`: indexed by `(user_id, created_at desc)`, `(user_id, strategy_id, created_at desc)`.
- `backtest_trades`: indexed by `(user_id, run_id, trade_number)` (unique) and `(user_id, run_id, exit_reason, net_pnl_usd)`.
- All endpoints verify JWT `user_id` and return `404 NOT_FOUND` on unknown or cross-tenant `run_id` / `trade_number`.

## 7. Decisions (recommended defaults locked 2026-12-17)

1. **Spread-to-SL hard ceiling:** Default `max_spread_to_sl_ratio = 0.15`; allow advanced users to opt up to an absolute schema ceiling of `0.25` with a visible warning badge.
2. **Swap rollover schedule:** Standardize on `21:00 UTC` rollover (NY 17:00 EST winter, configurable per broker/DST offset) with Wednesday `3x` swap convention in `SymbolSpec` defaults.
3. **Trade storage boundary:** Store `backtest_trades` in a dedicated MongoDB collection indexed by `(user_id, run_id, trade_number)` to keep `BacktestRun` documents well under the 16 MB BSON limit and enable indexed context/filter queries.

## 8. Done when

1. Unit tests prove zero intrabar lookahead: a bar that hits initial SL and also crosses `be_trigger_r` closes at initial SL, never at break-even or trailing SL.
2. Unit tests prove `reconcile_backtest_accounting()` holds to exact `Decimal` cent precision across swaps, commissions, partial/floored `lot_step` sizing, and skipped `< min_lot` / spread-blocked trades.
3. IS/OOS chronological split drops `embargo_bars` cleanly and computes independent `is_metrics` and `oos_metrics` (`avg_r`, `expectancy_r`, `sqn`).
4. `strategies` exposes `ema_atr_trend`, `rsi_mean_reversion`, and `london_ny_breakout_rr` (`2.5R` default) presets.
5. `GET /api/v1/backtester/runs/{run_id}/trades/{trade_number}/context` returns `<= 200` bars, sets `window_truncated=true` with two-anchor slicing on ultra-long trades, returns `404` for other users' runs, and `representative_picks` deterministically selects median-PnL trades.
