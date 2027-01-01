# 020 — Multi-Market & Multi-Symbol Strategy Backtesting (design)

- **Status:** done
- **Date:** 2026-12-29
- **Repos:** backend (`Trading-bot-backend`) · frontend counterpart: `trading-bot-frontend/specs/020-multi-market-backtesting-ui/design.md`
- **Services touched:** `backtester` (primary) · consumes existing `strategies` & `mt5-bridge` contracts (no breaking changes)

## 1. Intent

Today `backtester` executes one strategy version against a single `(symbol, timeframe)` pair (`POST /api/v1/backtester/runs`). Quantitative traders need to test **the same strategy version across multiple markets/instruments** (e.g., `EURUSD`, `GBPUSD`, `XAUUSD`, `NAS100`, `BTCUSD`) under consistent causal simulation, accurate per-symbol contract specs, and unified cross-market aggregation — preventing single-ticker overfitting and revealing where a strategy genuinely has edge before MT5 Demo (Spec `016`) or Live (Spec `018`) promotion.

## 2. Goals, non-goals, anti-goals

**Goals**
- Create a **Multi-Market Backtest Batch** (`POST /api/v1/backtester/batches`) accepting `1..20` symbols for one `(strategy_id, version_id, timeframe)` and shared risk/guard/validation configuration + optional `per_symbol_specs` overrides.
- Spawn real child `BacktestRun` documents (tagged with `batch_id`) and execute them through the existing causal `ExecuteBacktestJob` pipeline under a bounded `asyncio.Semaphore` (`batch_max_concurrency = 2` default for `harrylab-dell`'s 4-thread CPU).
- Expand `SymbolSpec.for_symbol()` with multi-asset defaults (`forex`, `forex_jpy`, `metals`, `indices`, `energy`, `crypto`) and track `spec_source: "override" | "default"` per symbol item.
- Compute deterministic cross-market aggregate metrics (`BacktestBatchAggregate`):
  - Counts: `total_symbols`, `completed_symbols`, `failed_symbols`, `passed_symbols`
  - Pass rule (v1 transparent & deterministic): `net_profit > 0`, `profit_factor >= 1.15`, `total_trades >= 10`
  - Cross-market stats: `pass_rate_pct`, `median_profit_factor`, `mean_expectancy_r`, `mean_return_pct`, `worst_max_drawdown_pct`, `best_symbol`, `worst_symbol`
  - Normalized equity series: per-symbol `% return` curves (`(equity - initial_balance) / initial_balance * 100`) + an equal-weight composite `% return` curve aligned across timestamps.
- Support partial-failure resilience: if one symbol fails (e.g., missing candles or integrity failure), its child run records `status = "failed"` with `error_message` while remaining symbols finish; the parent batch finishes in `partial_failed` (or `completed` if all succeed, `failed` if all fail).
- Expose `GET /api/v1/backtester/batches`, `GET /api/v1/backtester/batches/{batch_id}`, and `PATCH /api/v1/backtester/batches/{batch_id}/favorite` with strict multi-tenant `user_id` isolation and standard `trading_shared` envelope/pagination.

**Non-goals**
- Shared-margin portfolio engine simulating simultaneous cross-asset exposure/correlation in a single account balance (deferred to a future portfolio spec).
- Multi-symbol live deployments in `execution` (each live/demo deployment remains 1 strategy version × 1 symbol per Spec `016`/`018` risk isolation).

**Anti-goals**
- Duplicating the causal simulator or metric formulas for batches (every symbol MUST execute via `RunBacktest` + `ExecuteBacktestJob`).
- Unbounded concurrent execution that saturates CPU/RAM on `harrylab-dell`.
- Silently applying FX `100_000` contract size to `NAS100` or `BTCUSD`.

## 3. Constraints & Locked Decisions (Owner-approved 2026-12-29)

- **D1 — Child `BacktestRun`s + `Semaphore(2)`:** Every symbol creates a real `BacktestRun` (`batch_id` set) executed via `ExecuteBacktestJob` under `asyncio.Semaphore(settings.batch_max_concurrency)` (default `2`), reusing 100% of Spec `010` rigor/trades/benchmarks/Trade Inspector and Spec `016` Broker Demo launch.
- **D2 — Normalized `% Return` Overlay + Equal-Weight Composite + Matrix:** Batch detail exposes normalized `% return` curves per completed symbol, an equal-weight composite `% return` curve, cross-market KPI aggregates, and `K / N` pass-rate status.
- **D3 — Partial Failure & Missing Candles:** Missing candles fail only that child symbol (`partial_failed` parent status); UI shows `Ready` vs `Missing Candles` with 1-click **"Sync Missing from MT5"**.
- **D4 — Multi-Asset `SymbolSpec.for_symbol()` + `per_symbol_specs` Overrides:** Accurate built-in defaults across FX, JPY, Metals (`XAU`, `XAG`), Indices (`NAS100`/`US100`/`US30`/`SPX500`/`GER40`/`DAX`/`UK100`/`JP225`), Energy (`USOIL`/`WTI`/`UKOIL`/`BRENT`), and Crypto (`BTC`, `ETH`, `SOL`, `XRP`, `LTC`), overridable per symbol via `per_symbol_specs` (auto-filled in UI from connected MT5 `BridgeSymbolSpec` when available), with explicit `spec_source` indicator.
- **Hexagonal rule:** Domain (`domain/models.py`, `domain/batch_metrics.py`) and application (`application/use_cases/batches.py`) never import FastAPI, Motor, PyMongo, or pydantic-settings.
- **Multi-tenant rule:** Every `backtest_batches` document has `user_id`; every repository query filters by `user_id`.

## 4. Domain Model & Algorithms

### 4.1 New / Extended Domain Entities (`domain/models.py`)
- `BatchStatus(StrEnum)`: `pending | running | completed | partial_failed | failed`
- `AssetClass(StrEnum)`: `forex | forex_jpy | metals | indices | energy | crypto`
- `SymbolSpec.classify_asset_class(symbol: str) -> AssetClass` & extended `SymbolSpec.for_symbol(symbol: str) -> SymbolSpec`
- `BacktestRun`: additive optional field `batch_id: str | None = None` (backward-compatible default `None`).
- `BatchSymbolItem`: `symbol`, `run_id`, `asset_class`, `spec_source` (`"override" | "default"`), `status` (`RunStatus`), `error_message`, `net_profit`, `return_pct`, `profit_factor`, `sharpe_ratio`, `max_drawdown_pct`, `win_rate_pct`, `expectancy_r`, `total_trades`, `passed` (`bool`).
- `NormalizedEquitySeries`: `symbol`, `points: list[tuple[datetime, Decimal]]` (downsampled to ≤ 200 points per symbol for compact JSON payloads while preserving first/last and extrema).
- `BacktestBatchAggregate`: `total_symbols`, `completed_symbols`, `failed_symbols`, `passed_symbols`, `pass_rate_pct`, `median_profit_factor`, `mean_expectancy_r`, `mean_return_pct`, `worst_max_drawdown_pct`, `best_symbol`, `worst_symbol`, `symbol_curves: list[NormalizedEquitySeries]`, `composite_curve: list[tuple[datetime, Decimal]]`.
- `BacktestBatch`: `id`, `user_id`, `strategy_id`, `version_id`, `strategy_name`, `timeframe`, `symbols: list[str]`, `run_ids: dict[str, str]`, `spec_sources: dict[str, str]`, `initial_balance`, `start_date`, `end_date`, `status: BatchStatus`, `is_favorite: bool`, `created_at`, `started_at`, `finished_at`, `error_message`, `items: list[BatchSymbolItem]`, `aggregate: BacktestBatchAggregate | None`.

### 4.2 Pure Domain Aggregation (`domain/batch_metrics.py`)
- `evaluate_symbol_pass(metrics: RiskMetrics) -> bool`:
  `metrics.total_trades >= 10 and metrics.net_profit > Decimal("0") and metrics.profit_factor >= Decimal("1.15")`
- `normalize_equity_curve(curve: list[EquityPoint], initial_balance: Decimal, max_points: int = 200) -> list[tuple[datetime, Decimal]]`
- `compute_composite_curve(symbol_curves: list[NormalizedEquitySeries], max_points: int = 200) -> list[tuple[datetime, Decimal]]`:
  Union of sorted timestamps across completed runs; for each timestamp, takes each symbol's latest available `% return` (0% before its first point) and averages equally (`sum / N`).
- `compute_batch_aggregate(items: list[BatchSymbolItem], curves_by_symbol: dict[str, list[EquityPoint]], initial_balance: Decimal) -> BacktestBatchAggregate`

## 5. Ports, Adapters & Persistence

### 5.1 Repository Port (`application/ports/repositories.py`)
- `BacktestBatchRepository(Protocol)`:
  - `create(batch: BacktestBatch) -> BacktestBatch`
  - `get(user_id: str, batch_id: str) -> BacktestBatch | None`
  - `list_by_user(user_id: str, *, strategy_id: str | None = None, favorites_only: bool = False) -> list[BacktestBatch]`
  - `update(batch: BacktestBatch) -> BacktestBatch`
  - `set_favorite(user_id: str, batch_id: str, is_favorite: bool) -> BacktestBatch | None`

### 5.2 MongoDB Collection (`backtester_db.backtest_batches`)
- Indexes:
  - `(user_id, created_at DESC)`
  - `(user_id, strategy_id, created_at DESC)`
  - `(user_id, is_favorite, created_at DESC)`
- Existing `backtest_runs`: additive nullable `batch_id` field + sparse index `(user_id, batch_id)`.

### 5.3 Use Cases (`application/use_cases/batches.py`)
- `CreateBacktestBatch`: validates `1 <= len(unique_symbols) <= 20`, deduplicates & uppercases symbols, resolves strategy once via `StrategyGateway`, creates N child `BacktestRun`s via `RunBacktest.execute(..., batch_id=batch_id, symbol_spec_override=per_symbol_specs.get(sym))`, persists `BacktestBatch` (`status=PENDING`), returns `BacktestBatch`.
- `ExecuteBacktestBatch`: marks batch `RUNNING`, executes each child `run_id` via `ExecuteBacktestJob.execute(user_id, run_id)` guarded by `asyncio.Semaphore(max_concurrency)` (`return_exceptions=True` so one failure never cancels siblings), updates progress after each completed child run so polling reflects live `completed_symbols / total_symbols`, computes `BacktestBatchAggregate` from final child runs, sets final status (`COMPLETED`, `PARTIAL_FAILED`, or `FAILED`).
- `ListBacktestBatches`, `GetBacktestBatch`, `SetBatchFavorite`.

### 5.4 HTTP Endpoints (`adapters/inbound/http/router.py`, prefix `/api/v1/backtester`)
- `POST /api/v1/backtester/batches` (`202 Accepted`) → `SuccessResponse[BatchEnvelope]` (schedules `ExecuteBacktestBatch` via `BackgroundTasks`)
- `GET /api/v1/backtester/batches` (`200 OK`, paginated + `?strategy_id=&favorites_only=`) → `SuccessResponse[Page[BacktestBatchSummaryOut]]`
- `GET /api/v1/backtester/batches/{batch_id}` (`200 OK`) → `SuccessResponse[BacktestBatchDetailOut]`
- `PATCH /api/v1/backtester/batches/{batch_id}/favorite` (`200 OK`) → `SuccessResponse[BacktestBatchSummaryOut]`

## 6. Security & Reliability

- Strict `user_id` scoping on all batch & child run reads/writes (returns `404 BACKTEST_BATCH_NOT_FOUND` on cross-tenant IDs).
- Symbol count hard-capped at `20` per batch (`422 INVALID_BACKTEST_REQUEST` if `0` or `> 20`).
- Bounded concurrency (`BACKTESTER_BATCH_MAX_CONCURRENCY`, default `2`, range `1..4`) prevents CPU/RAM exhaustion on `harrylab-dell`.

## 7. Done when

- Domain unit tests cover `SymbolSpec.for_symbol` across all 6 asset classes, `evaluate_symbol_pass`, normalized `%` curves, composite equal-weight curve, and edge cases (empty / partial failures / single symbol).
- Use-case & integration tests cover batch creation, bounded concurrent execution, partial-failure status (`partial_failed`), live progress updates, cross-tenant isolation, favorite toggle, and `test_architecture.py` hexagonal boundaries.
- Frontend Spec `020` UI (`MultiMarketSymbolPicker`, `MultiMarketComparisonPanel`, store/API/i18n/tests) integrates seamlessly with these exact endpoints.
- `pytest`, `ruff check`, `ruff format --check`, `vitest`, `nuxi typecheck`, and `npm run build` all pass.
