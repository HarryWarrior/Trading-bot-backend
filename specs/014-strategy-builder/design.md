# 014 — Custom Strategy Builder: Declarative Causal Rule Engine (design)

- **Status:** done
- **Date:** 2026-12-18
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/014-strategy-builder-ui/design.md`
- **Services touched:** `strategies` (DSL schema, AST validator, causal evaluator, starter blueprints, immutable versioning), `backtester` (executes `custom_dsl` `StrategyVersion` under [010](../010-backtest-rigor-and-trade-inspector/design.md) rigor), `execution` (executes exact same `custom_dsl` `StrategyVersion` under [003](../003-strategy-backtest-live/design.md) `Mandate` and `HALT`)
- **Depends on:** [003](../003-strategy-backtest-live/design.md) (`strategies`, `backtester`, `execution`, `Mandate`, `HALT`), [010](../010-backtest-rigor-and-trade-inspector/design.md) (`RiskConfig`, `ExecutionGuards`, `BenchmarkSuite`, `CostSensitivityReport`, `PeriodStabilityReport`), [011](../011-contextual-help-and-tutorials/design.md) (help topic IDs)
- **Related specs:** [012](../012-history-strategy-draft-and-replay/design.md) (history-to-strategy draft can emit editable DSL versions in future), [013](../013-hybrid-ai-strategies-and-training/design.md) (`HybridStrategySpec` Slot A `user_strategy` consumes `custom_dsl` strategies seamlessly)

## 1. Intent

Spec [003](../003-strategy-backtest-live/design.md) and Spec [010](../010-backtest-rigor-and-trade-inspector/design.md) established institutional-grade simulation rigor, paper/live parity, and curated presets (`ema_atr_trend`, `rsi_mean_reversion`, `london_ny_breakout_rr`), but traders can only tune numeric parameters inside fixed `template_key` code templates. Moving beyond fixed templates requires letting traders **compose their own entry/exit rules, multi-indicator filters, and multi-timeframe alignments, and version them (`v1`, `v2`, ...)**—without introducing arbitrary Python `eval()`/`exec()`, lookahead bias, or divergence between backtesting, paper trading, and live MT5 execution.

This spec introduces a **closed, strongly-typed Declarative Rule AST (`StrategyDefinition` JSON DSL)** inside `strategies`, evaluated by a single pure-Python causal interpreter shared across `strategies`, `backtester` (`010`), and `execution` (`003`), paired with **5 Phase 1 Starter Blueprints** specifically engineered for FX/CFD robustness.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Closed Declarative Rule AST (`StrategyDefinition` JSON DSL):** replace/complement fixed `template_key` presets with a typed, versioned JSON rule tree stored on `UserStrategy` (`kind: "custom_dsl"`) and immutable `StrategyVersion` (`v1`, `v2`, ... with `definition_sha256`).
- **Single Causal Execution Path:** strictly causal `bars[:k+1]` closed-bar evaluation (zero Python `eval()`/`exec()`, zero arbitrary code execution) shared identically by `strategies` preview/validation, `backtester` (`010`), and `execution` (`003` paper & live).
- **Bounded FX/CFD Indicator Catalog:** `EMA`, `SMA`, `RSI`, `ATR`, `ADX`, `BollingerBands`, `DonchianChannel`, `MACD`, `SessionRangeBox`, and `HigherTimeframeEMA` (strictly completed higher-timeframe bars only — zero intrabar HTF lookahead).
- **Expressive Condition AST:** `AND`, `OR`, `NOT`, `GT`, `LT`, `CROSSES_ABOVE`, `CROSSES_BELOW`, `BETWEEN`, `IN_SESSION_UTC`, and `PRICE_RELATION` (`close > ema`, `high > donchian_high[1]`, etc.) with explicit causal bar lookback offsets (`offset >= 0`, where `0` = latest closed bar `k`).
- **Structured Entry/Exit + Spec `010` Risk Integration:** `long_entry`, `short_entry`, optional `long_exit` / `short_exit`, coupled directly with Spec `010` `RiskConfig` (`sl_mode`, `tp_mode`, `sizing_mode`, `be_trigger_r`, `trail_mode`) and `ExecutionGuards` (`session_start_utc`, `session_end_utc`, `max_spread_pips`, `max_spread_to_sl_ratio`).
- **Deterministic Validation & Safety Gates:** AST cycle/depth/node limits, closed allowlist validation, automatic `warmup_bars` computation, strict `user_id` multi-tenant isolation (`404` on cross-tenant IDs), and mandatory Spec `010` backtest rigor verification (Buy-and-Hold + Monte Carlo + Cost Sensitivity + IS/OOS) before Spec `003` Paper/Live promotion.
- **5 Phase 1 Starter Blueprints:** ship `ema_pullback_rsi`, `donchian_atr_breakout`, `bb_adx_mean_reversion`, `mtf_ema_bias_entry`, and `session_sweep_reversal` as valid `StrategyDefinition` blueprints ready to clone, customize, and backtest.

**Non-goals**
- Executing arbitrary user-submitted Python, PineScript, MQL5, or `eval()`/`exec()` expressions in production services (sandboxed code experiments stay in `trading-ai-lab` [008](../008-ai-experimentation-lab/design.md)).
- Visual drag-and-drop node-graph compilation or multi-leg options/portfolio basket rules in v1.
- Modifying `backtester` (`010`) simulation physics (pessimistic SL-before-TP, `Decimal` accounting, swaps, benchmarks) or `execution` (`003`) `Mandate`/`HALT` invariants.
- Exposing a public strategy marketplace or copy-trading feed in v1 (deferred beyond `005`).

**Anti-goals**
- Allowing Python `eval()`, `exec()`, `compile()`, `pickle`, or dynamic expression strings (`"close > ema(20)"`) inside the rule engine.
- Leaking future/partial higher-timeframe bars in `HigherTimeframeEMA` (e.g., reading the still-forming H4 candle's final `close` during an M15 bar inside that H4 window).
- Using `SessionRangeBox` high/low values before the reference session window has closed.
- Running a different rule interpreter in `backtester` vs `execution` (`paper`/`live`).
- Letting users promote a `custom_dsl` strategy version to `paper` or `live` without passing a matching Spec `010` backtest run for that exact `definition_sha256`.
- Returning `403` instead of `404` for cross-tenant `strategy_id` or `version_id` lookups.

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `strategies/domain/` uses `stdlib`, `dataclasses`, `decimal`, `math`, `hashlib`, and `datetime` only (zero FastAPI/Motor/Pydantic imports in `domain/`). Both `backtester` and `execution` consume compiled/validated `StrategyDefinition` snapshots via explicit `Protocol` ports (`StrategyCatalogGateway` / `StrategySource`), never reading `strategies_db` directly.
- **Closed-bar causality (`003`, `010`):** At simulation/live step `k`, the evaluator receives only `bars[:k+1]` (where `bar[k]` is already closed). Indicators at `offset=0` read `bar[k]`; `offset=n` reads `bar[k - n]`. Negative offsets are forbidden at schema and domain layers.
- **Multi-tenancy (`.agents/rules/security.md`):** Every `UserStrategy`, `StrategyVersion`, and builder audit event carries `user_id`. Cross-tenant reads/mutations return `404 NOT_FOUND`.
- **Real data only:** Validation dry-runs and backtests operate strictly on real candles from `MarketDataSource` (`mt5-bridge` / `mt5` / user-uploaded OHLCV), never synthetic/random bars.
- **API contracts (`.agents/rules/api-contracts.md`):** All endpoints return `trading_shared` `ok(...)` / `AppError` envelopes, `snake_case` JSON, ISO-8601 UTC `Z` timestamps, and English-only error messages and codes.
- **SaaS-safe licenses:** Pure clean-room Python indicator & AST evaluation (`MIT`/`Apache-2.0`/`BSD`-compatible dependencies only; zero `GPL`/`AGPL`/`Commons-Clause` libraries such as `TA-Lib` wrappers if GPL-tainted or `backtesting.py`/`vectorbt`).

## 4. Research

| Candidate / Pattern | License | Fit & Role | Verdict |
|---|---|---|---|
| Clean-room Typed JSON AST (`StrategyDefinition`) + pure Python causal evaluator | Own code | Zero `eval()` attack surface, strict JSON Schema/Pydantic validation, deterministic `definition_sha256`, exact `bars[:k+1]` causality, 100% parity across `strategies`, `backtester`, `execution` | **Adopted** |
| `RestrictedPython` / Python `ast.parse` expression sandbox | ZPL-2.1 | Harder to guarantee bounded runtime, tricky attribute escapes, poor structured UI round-tripping | **Rejected** (security & UX friction) |
| `simpleeval` / string formula parser (`"close > ema(20)"`) | MIT | Weak structural validation for UI block builders, error-prone string parsing, ambiguous HTF/session semantics | **Rejected** |
| `TA-Lib` / `pandas-ta` | BSD / MIT | Heavy C/pandas runtime overhead inside `domain/` for 10 standard OHLCV indicators | **Rejected in `domain/`** (implement clean-room causal indicators in pure Python/`Decimal`/`float` math and cross-verify outputs in `trading-ai-lab`) |

## 5. Approaches

1. **Closed Typed JSON Rule AST (`StrategyDefinition`) interpreted by a shared pure-Python Causal Evaluator (Chosen):**
   - *Pros:* Zero arbitrary code execution (`eval()`-free), trivial bidirectional serialization with the UI Condition Block Builder, deterministic `definition_sha256` hashing for immutable `StrategyVersion`s and promotion gates, bounded depth/CPU cost, and identical evaluation in `strategies`, `backtester` (`010`), and `execution` (`003`).
   - *Cons:* Users can only combine the closed catalog of indicators and operators (mitigated by covering the core FX/CFD indicator & price-action primitives and preserving `013` Hybrid / `006` ML slots for advanced quantitative features).
2. **User-authored Python DSL subset via `RestrictedPython`:**
   - *Pros:* Flexible syntax for programmers.
   - *Cons:* Sandbox bypass risks, non-trivial cycle/memory guards, cannot cleanly round-trip into a no-code UI block builder. *Rejected.*
3. **Transpile UI rules into generated Python modules per version:**
   - *Pros:* Raw Python speed.
   - *Cons:* Dynamic module loading (`importlib`) in production microservices creates security, memory-leak, and multi-worker cache synchronization hazards. *Rejected.*

## 6. Design

### 6.1 Domain Model: `StrategyDefinition` JSON DSL (`strategies/domain/`)

Existing Spec `003`/`010` curated strategies (`kind: "template"`, `template_key`) remain 100% supported. Custom strategies use `kind: "custom_dsl"` with an immutable `StrategyDefinition` stored on each `StrategyVersion` (`version_number: 1, 2, ...`):

- **`UserStrategy` (extended backward-compatibly with Spec `003`/`010`):**
  - `id: str`, `user_id: str`, `name: str`, `description: str | None`
  - `kind: Literal["template", "custom_dsl"] = "template"` (default `"template"` when `template_key` provided)
  - `template_key: str | None` (`null` when `kind == "custom_dsl"`)
  - `blueprint_key: str | None` (optional origin e.g. `"ema_pullback_rsi"`, `null` if built from scratch)
  - `active_version: int` (existing Spec `003`/`010` monotonic active version number, e.g., `1, 2, ...`)
  - `active_version_id: str | None = None` (optional convenience pointer to the active `StrategyVersion.id`)
  - `created_at: datetime`, `updated_at: datetime`
- **`StrategyVersion` (immutable once persisted; backward-compatible with Spec `003`/`010`):**
  - `id: str`, `strategy_id: str`, `user_id: str`, `version_number: int` (`1, 2, ...` monotonic)
  - `template_key: str | None` (`null` when `kind == "custom_dsl"`)
  - `causality_mode: Literal["closed_bar"] = "closed_bar"`
  - `params: dict[str, Any]` (for `"template"` kind; `{}` for `"custom_dsl"`)
  - `definition: StrategyDefinition | None` (required when `kind == "custom_dsl"`)
  - `definition_sha256: str | None` (canonical sorted-JSON SHA-256 of `definition` + `risk_config` + `execution_guards`)
  - `warmup_bars: int` (server-computed minimum closed bars required before signals can fire)
  - `notes: str | None = None`
  - `risk_config: RiskConfig | dict[str, Any] | None` (Spec `010` model: `sl_mode`, `tp_mode`, `sizing_mode`, `be_trigger_r`, `trail_mode`)
  - `execution_guards: ExecutionGuards | dict[str, Any] | None` (Spec `010` model: `session_start_utc`, `session_end_utc`, `max_spread_pips`, `max_spread_to_sl_ratio`)
  - `last_rigor_run_id: str | None` (latest verified Spec `010` `BacktestRun` ID matching this `version_id`)
  - `created_at: datetime`

#### Indicator Catalog (`IndicatorSpec` — closed allowlist)

Every indicator declared in `StrategyDefinition.indicators` has a unique local `id` (slug `^[a-z][a-z0-9_]{1,31}$`), `type`, and bounded parameters:

| `type` | Parameters (with hard bounds) | Outputs | Causal Warmup Formula |
|---|---|---|---|
| `EMA` | `period` (`2..500`), `source` (`open\|high\|low\|close`, default `close`) | `value` | `period * 2` (stabilized EMA seed) |
| `SMA` | `period` (`2..500`), `source` (`open\|high\|low\|close`, default `close`) | `value` | `period` |
| `RSI` | `period` (`2..100`), `source` (`close\|hlc3`, default `close`) | `value` (`0..100`) | `period + 1` |
| `ATR` | `period` (`2..100`) | `value` (`>= 0`) | `period + 1` |
| `ADX` | `period` (`2..100`) | `adx`, `plus_di`, `minus_di` | `period * 2` |
| `BollingerBands` | `period` (`5..200`, default `20`), `std_dev` (`0.5..5.0`, default `2.0`), `source` (`close`) | `upper`, `middle`, `lower`, `bandwidth` | `period` |
| `DonchianChannel` | `period` (`2..200`, default `20`) | `high`, `low`, `middle` | `period` |
| `MACD` | `fast_period` (`2..100`, default `12`), `slow_period` (`5..250`, default `26`, `slow > fast`), `signal_period` (`2..50`, default `9`) | `line`, `signal`, `hist` | `slow_period + signal_period` |
| `SessionRangeBox` | `session_start_utc` (`0..23`), `session_end_utc` (`0..23`, supports overnight wrap e.g. `22..06`) | `high`, `low`, `midpoint`, `is_ready` (`0\|1`) | `max(24, ceil(48h / tf_hours))` |
| `HigherTimeframeEMA` | `htf` (`M15\|M30\|H1\|H4\|D1`, must be strictly `> strategy.base_timeframe`), `period` (`2..200`), `source` (`close`) | `value` | `period * 2 * (htf_minutes / base_tf_minutes)` |

**Locked Indicator Mathematical Definitions & Zero-Lookahead Laws:**
1. **SMA-Seeded EMA (`EMA`, `HigherTimeframeEMA`, `MACD`):**
   - `EMA(period)` and `HigherTimeframeEMA(htf, period)` seed the initial EMA value at index `period - 1` using the arithmetic mean (`SMA`) of the first `period` closed values (`sum(x[:period]) / period`), then advance causally for `i >= period` with `alpha = 2 / (period + 1)`, `ema[i] = alpha * x[i] + (1 - alpha) * ema[i - 1]`.
   - `MACD(fast_period, slow_period, signal_period)` uses SMA-seeded EMAs for both `fast` and `slow` legs (`macd_line[i] = fast_ema[i] - slow_ema[i]`, first defined at index `slow_period - 1`), and an SMA-seeded `EMA(signal_period)` over defined `macd_line` values for `signal` (first defined at `slow_period + signal_period - 2`), with `hist[i] = macd_line[i] - signal[i]`. The `slow_period + signal_period` warmup ensures non-`None` `line`, `signal`, and `hist` with a 1-bar margin.
2. **Wilder RMA (`ATR`, `ADX`, `RSI`) & Bollinger Population Std Dev:**
   - `ATR(period)` computes True Range (`tr[0] = high[0] - low[0]`, `tr[i] = max(high[i] - low[i], |high[i] - close[i-1]|, |low[i] - close[i-1]|)` for `i >= 1`), seeds with an `SMA` of `period` TR values, and updates via **Wilder's RMA** (`rma[i] = (rma[i - 1] * (period - 1) + tr[i]) / period`) with warmup `period + 1`. **Zero-ATR guard:** when `RiskConfig.sl_mode == "atr_multiple"` and `atr <= 0` at entry evaluation, suppress/skip entry sizing (`skipped_risk_too_small_count += 1`) rather than dividing by zero or opening an unguarded position.
   - `RSI(period)` uses Wilder's RMA on upward/downward closes (warmup `period + 1`) with the **flat-bar rule**: if `avg_gain == 0` and `avg_loss == 0`, return `50.0` (neutral); if `avg_loss == 0` and `avg_gain > 0`, return `100.0`; if `avg_gain == 0` and `avg_loss > 0`, return `0.0`.
   - `BollingerBands(period, std_dev, source)` uses `middle = SMA(source, period)` and **population standard deviation (`ddof = 0`)**: `std = sqrt(mean((x - middle)^2))`, `upper = middle + std_dev * std`, `lower = middle - std_dev * std`, and `bandwidth = (upper - lower) / middle` (`0.0` when `middle == 0`).
3. **`HigherTimeframeEMA` Zero-Lookahead Law:** At base bar `k` with `bar[k].close_time = bar[k].time + base_tf_delta`, the evaluator constructs the HTF series exclusively from HTF bars `h` satisfying `h.close_time <= bar[k].close_time`. An open/partial HTF bar whose `h.close_time > bar[k].close_time` is **never** visible.
4. **`SessionRangeBox` Validation & Zero-Lookahead Law:**
   - Validator MUST reject `session_start_utc == session_end_utc` (`422 VALIDATION_ERROR`) and MUST reject `SessionRangeBox` when `base_timeframe == "D1"` (`422 VALIDATION_ERROR`).
   - Computes the completed session's `[high, low]` strictly after the session end hour has closed (`bar[k].close_time >= session_end_utc`), holding that frozen range until the next day's session closes. While inside the active reference session OR when `box_bars == 0` (weekend or data gap), `SessionRangeBox` returns `is_ready = 0` and `high = low = midpoint = None`. Any condition reading a `None` indicator output evaluates safely to `False`.

#### Condition AST (`ConditionNode` — closed allowlist)

- **Logical Combinators:**
  - `AND`: `{ "op": "AND", "children": [ConditionNode, ...] }` (`1..16` children)
  - `OR`: `{ "op": "OR", "children": [ConditionNode, ...] }` (`1..16` children)
  - `NOT`: `{ "op": "NOT", "child": ConditionNode }`
- **Predicate Nodes:**
  - `GT`: `{ "op": "GT", "left": Operand, "right": Operand }` (`left > right`)
  - `LT`: `{ "op": "LT", "left": Operand, "right": Operand }` (`left < right`)
  - `CROSSES_ABOVE`: `{ "op": "CROSSES_ABOVE", "left": SeriesOperand, "right": Operand }` — true on bar `k` iff `left[offset+1] <= right[offset+1]` AND `left[offset] > right[offset]` (strictly causal 2-bar check; the `+ 1` bar requirement is included directly in `warmup_bars`)
  - `CROSSES_BELOW`: `{ "op": "CROSSES_BELOW", "left": SeriesOperand, "right": Operand }` — true on bar `k` iff `left[offset+1] >= right[offset+1]` AND `left[offset] < right[offset]`
  - `BETWEEN`: `{ "op": "BETWEEN", "target": Operand, "min": Operand, "max": Operand }` (`min <= target <= max`, requires `min <= max` when constant)
  - `IN_SESSION_UTC`: `{ "op": "IN_SESSION_UTC", "start_hour_utc": int (0..23), "end_hour_utc": int (0..23) }` (supports wrap-around e.g. `22..06`)
  - `PRICE_RELATION`: `{ "op": "PRICE_RELATION", "price_field": "open|high|low|close", "price_offset": int (0..50), "comparator": "GT|LT|GTE|LTE", "target": Operand }` (ergonomic node for rules like `close > ema_200`, `high > donchian[1].high`, or `low[1] < session_box.low`)
- **`Operand` Union:**
  - `PriceFieldOperand`: `{ "kind": "price", "field": "open|high|low|close", "offset": int (0..50) }`
  - `IndicatorOutputOperand`: `{ "kind": "indicator", "indicator_id": str, "output": str, "offset": int (0..50) }`
  - `ConstantOperand`: `{ "kind": "constant", "value": Decimal }` (finite numeric bounds `-1_000_000 .. 1_000_000`, zero `NaN`/`Inf`)
  - Optional `atr_adjustment` on `Operand`: `{ "atr_indicator_id": str, "multiplier": Decimal }` (`-5.0 .. +5.0`, e.g. `ema_20 - 0.5 * atr_14` without needing an arbitrary arithmetic expression parser).

#### Entry, Exit, Risk & Guard Blocks (`StrategyDefinition`)

```json
{
  "schema_version": 1,
  "base_timeframe": "M15",
  "supported_symbols": ["EURUSD", "GBPUSD"],
  "indicators": [ ... ],
  "rules": {
    "long_entry": { "op": "AND", "children": [ ... ] },
    "short_entry": { "op": "AND", "children": [ ... ] },
    "long_exit": null,
    "short_exit": null
  },
  "conflict_policy": "skip"
}
```

- At least one of `long_entry` or `short_entry` MUST be non-null.
- `long_exit` / `short_exit` are optional indicator/rule exit triggers; protective SL/TP, break-even (`be_trigger_r`, `be_offset_pips`), and monotonic trailing (`trail_mode`) are always enforced by Spec `010` `RiskConfig`, and session/spread limits by `ExecutionGuards`.
- **Conflict policy (`long_entry` vs `short_entry`):** if both `long_entry` and `short_entry` trigger on bar `k`, `conflict_policy: "skip"` (default) emits no entry and increments `conflicting_signal_count` for auditability.
- **`long_exit` / `short_exit` Execution Parity & Same-Bar Precedence (`exit`-before-`entry`):**
  - `CausalSignal` (shared in `strategies` and `backtester`) carries explicit `exit_long: bool = False` and `exit_short: bool = False` fields (mirrored in `context["exit_long"]` / `context["exit_short"]` and `CausalSignalOut` for backward-compatible HTTP serialization).
  - **Same-bar precedence (`exit`-before-`entry`):** if `long_exit` and `long_entry` both evaluate `True` on bar `k`, `CausalDslEvaluator` sets `exit_long=True` and suppresses the new `long_entry` on bar `k` (symmetrically, if `short_exit` and `short_entry` both fire on bar `k`, `exit_short=True` and new `short_entry` is suppressed on bar `k`).
  - Inside `backtester_service/domain/simulator.py` (`run_causal_simulation`) and `execution` (`advance()`), a pending signal from bar `t - 1` executes at bar `t` open in strict order: (1) close matching open `BUY` if `pending.exit_long` (or `desired_side == "SELL"`) and close matching open `SELL` if `pending.exit_short` (or `desired_side == "BUY"`) with `exit_reason="SIGNAL"`, then (2) open new position if `desired_side` is set and `pos is None`.
- **No-Lookahead Intrabar Parity:** `CausalDslEvaluator.on_bar(CausalMarketView, open_positions, equity)` produces `list[OrderIntent]` identically inside `backtester` (`010` `advance()`) and `execution` (`003` paper & live `advance()`).

### 6.2 Validation, Safety & Promotion Rigor Gate

1. **AST Structural & Safety Validator (`StrategyAstValidator`):**
   - Rejects any unknown indicator `type`, unknown `output` field, unknown `op`, or unknown `indicator_id` reference (`422 VALIDATION_ERROR` with exact JSON path e.g. `rules.long_entry.children[1].indicator_id`).
   - Enforces hard complexity bounds to prevent CPU DoS:
     - `max_indicators <= 12`
     - `max_ast_depth <= 6`
     - `max_ast_nodes <= 64`
     - `max_lookback_offset <= 50`
     - No cycles (guaranteed by tree-only AST schema with no node-to-node references).
   - Validates `HigherTimeframeEMA.htf > base_timeframe` (rejects equal or lower timeframes), `SessionRangeBox.session_start_utc != session_end_utc`, and rejects `SessionRangeBox` when `base_timeframe == "D1"`.
   - **Unified Recursive AST `warmup_bars` Formula (single source of truth):**
     - `operand_warmup(op)`:
       - `ConstantOperand`: `0` (if `atr_adjustment` is present: `indicator_warmup(atr_id)`)
       - `PriceFieldOperand`: `1 + op.offset` (if `atr_adjustment` is present: `max(1 + op.offset, indicator_warmup(atr_id) + op.offset)`)
       - `IndicatorOutputOperand`: `indicator_warmup(op.indicator_id) + op.offset` (if `atr_adjustment` is present: `max(..., indicator_warmup(atr_id) + op.offset)`)
     - `node_warmup(node)`:
       - `AND` / `OR`: `max((node_warmup(c) for c in children), default=1)`
       - `NOT`: `node_warmup(child)`
       - `IN_SESSION_UTC`: `1`
       - `GT` / `LT`: `max(operand_warmup(left), operand_warmup(right))`
       - `BETWEEN`: `max(operand_warmup(target), operand_warmup(min), operand_warmup(max))`
       - `PRICE_RELATION`: `max(1 + price_offset, operand_warmup(target))` (also includes `indicator_warmup(target.atr_adjustment.atr_indicator_id) + price_offset` / `operand` offset when `atr_adjustment` is set)
       - `CROSSES_ABOVE` / `CROSSES_BELOW`: `max(operand_warmup(left) + 1, operand_warmup(right) + 1)` (applies `extra = 1` to **both** operands)
     - Strategy `warmup_bars = max([node_warmup(r) for r in (long_entry, short_entry, long_exit, short_exit) if r is not None], default=1)` persisted on `StrategyVersion`.
     - **Runtime gate:** `len(visible) >= strategy.warmup_bars` (no extra `+1` double-counting). If `len(visible) < strategy.warmup_bars`, evaluator returns `[]` (`HOLD`) safely — never crashing or trading on `None`/`NaN`.
2. **Mandatory Backtest Rigor Gate (`010` → `003`):**
   - Before a `custom_dsl` `StrategyVersion` can be promoted to `paper` or `live` in `execution` (`003`), `POST /api/v1/strategies/{id}/versions/{version_id}/promotion-readiness` queries `backtester` (`010`) over HTTP and requires:
     - A completed `BacktestRun` bound to the exact `(strategy_id, version_id, definition_sha256)`.
     - `DataIntegrityReport.passed == true` (`010`).
     - Non-single validation (`validation_mode in {"is_oos_split", "train_val_test", "walk_forward"}`) with `PeriodStabilityReport` present (`010`).
     - `BenchmarkSuite` (`buy_and_hold` + `random_monte_carlo`) and `CostSensitivityReport` (`>= 1.5x` friction point) computed (`010`).
   - For `live` promotion (`003`), Spec `003` paper-trading gate (`min_paper_trades >= 10`, zero unresolved `BookMismatch`, immutable signed `Mandate` + `HALT`) continues to apply unchanged.

### 6.3 Recommended Phase 1 Starter Blueprints (5 Concrete Strategies & FX/CFD Rationale)

These 5 blueprints ship in `GET /api/v1/strategies/builder/catalog` as ready-to-clone `StrategyDefinition` + `RiskConfig` + `ExecutionGuards` presets. They cover all major FX/CFD market regimes (trend pullback, breakout, mean reversion, MTF structure, and session liquidity sweep) while demonstrating every DSL indicator and operator cleanly:

| # | Blueprint Key & Name | Market Regime & Best Pairs / TF | Exact DSL Indicators & Rules (`long_entry` / `short_entry` summary) | Spec `010` Risk & Guards | Why It Fits FX/CFD Rigor First |
|---|---|---|---|---|---|
| **1** | `ema_pullback_rsi` (**EMA Trend Pullback + RSI Recovery**) | Trending · `EURUSD`, `GBPUSD`, `USDJPY` · `M15` / `H1` | `EMA(200)` (`ema_macro`), `EMA(20)` (`ema_fast`), `RSI(14)` (`rsi_14`), `ATR(14)` (`atr_14`). **Long:** `close > ema_macro` AND `low[1] <= ema_fast[1]` AND `close > ema_fast` AND `rsi_14` `CROSSES_ABOVE` `45` (symmetric inverse for Short, `rsi_14` `CROSSES_BELOW` `55`). | `sl_mode=atr_multiple (1.5)`, `tp_mode=rr_multiple (2.2R)`, `be_trigger_r=1.0`, `sizing=risk_pct_equity (1%)`, London/NY `07..20 UTC`, `max_spread_to_sl_ratio=0.15` | High sample frequency across majors, enters *after* pullback exhaustion rather than chasing breakouts, naturally controls spread-to-SL ratio with `2.2R` asymmetric payoff. |
| **2** | `donchian_atr_breakout` (**Donchian Channel + ADX Volatility Breakout**) | Macro Trend / Breakout · `USDJPY`, `XAUUSD`, `GBPUSD` · `H1` / `H4` | `DonchianChannel(20)` (`dc_20`), `ADX(14)` (`adx_14`), `ATR(14)` (`atr_14`). **Long:** `close` `GT` `dc_20.high[1]` AND `adx_14.adx > 20` AND `adx_14.plus_di > adx_14.minus_di` (symmetric inverse for Short: `close < dc_20.low[1]` AND `adx_14.adx > 20` AND `adx_14.minus_di > adx_14.plus_di`). | `sl_mode=atr_multiple (2.0)`, `tp_mode=rr_multiple (3.0R)`, `trail_mode=atr (1.5)`, `sizing=risk_pct_equity (0.75%)`, `max_spread_to_sl_ratio=0.15` | Classic turtle-style robust trend capture with `dc_20[1]` non-lookahead shift; `ADX > 20` filters dead Asian chop, and trailing ATR lets tail trends pay for small false breakouts. |
| **3** | `bb_adx_mean_reversion` (**Bollinger Bands + Low-ADX Range Reversion**) | Ranging / Mean-Reverting · `EURUSD`, `EURGBP`, `AUDCAD` · `M15` / `H1` | `BollingerBands(20, 2.0)` (`bb_20`), `ADX(14)` (`adx_14`), `RSI(14)` (`rsi_14`), `ATR(14)` (`atr_14`). **Long:** `adx_14.adx < 20` AND `low[1] < bb_20.lower[1]` AND `close > bb_20.lower` AND `rsi_14 < 35`. **Optional `long_exit`:** `close > bb_20.middle` (symmetric inverse for Short). | `sl_mode=atr_multiple (1.5)`, `tp_mode=rr_multiple (1.6R)`, `be_trigger_r=0.9`, `session_start=07`, `session_end=19`, `max_spread_to_sl_ratio=0.12` | Solves the #1 failure mode of retail mean-reversion bots (getting run over in strong trends) via the strict `ADX < 20` regime gate and closed-bar band re-entry confirmation. |
| **4** | `mtf_ema_bias_entry` (**Multi-Timeframe H4 Bias + M15 MACD/EMA Trigger**) | Institutional MTF Trend · `EURUSD`, `XAUUSD`, `NAS100` · Base `M15` + `H4` | `HigherTimeframeEMA(H4, 50)` (`htf_ema_50`), `EMA(20)` (`ema_20`), `MACD(12, 26, 9)` (`macd`), `ATR(14)`. **Long:** `close > htf_ema_50` AND `close > ema_20` AND `macd.line` `CROSSES_ABOVE` `macd.signal` AND `macd.line < 0` (symmetric inverse for Short). | `sl_mode=atr_multiple (1.5)`, `tp_mode=rr_multiple (2.5R)`, `be_trigger_r=1.0`, `trail_mode=r_multiple (1.0)`, London/NY `07..20 UTC` | Demonstrates zero-lookahead MTF alignment (`htf_ema_50` reads strictly closed `H4` candles only) paired with crisp `M15` momentum timing and high `2.5R` payoff. |
| **5** | `session_sweep_reversal` (**London/NY Liquidity Sweep Reversal**) | Session Fakeout / Mean-Reversion · `EURUSD`, `GBPUSD`, `XAUUSD` · `M15` | `SessionRangeBox(00..07 UTC)` (`asian_box`), `RSI(14)` (`rsi_14`), `ATR(14)` (`atr_14`). **Long:** `IN_SESSION_UTC(07..16)` AND `asian_box.is_ready > 0` AND `low[1] < asian_box.low` AND `close[1] < asian_box.low` AND `close > asian_box.low` AND `rsi_14 < 45` (symmetric inverse above `asian_box.high` for Short). | `sl_mode=atr_multiple (1.25)`, `tp_mode=rr_multiple (2.5R)`, `be_trigger_r=1.0`, `session_start=07`, `session_end=16`, `max_spread_to_sl_ratio=0.15` | Captures London-open stop-hunts around the completed Asian range (`00..07 UTC`) with exact box-reclaim confirmation, tight invalidation SL, and `2.5R` target. |

### 6.4 Locked JSON API Contract (Backend `snake_case` ↔ Frontend `camelCase`)

All endpoints return `trading_shared.envelope.SuccessResponse[T]` (`ok(data, version, ...)`), with ISO-8601 UTC `Z` datetimes. Existing Spec `003`/`010` endpoints remain 100% backward-compatible.

#### 1) `GET /api/v1/strategies/builder/catalog` (`BuilderCatalogOut` ↔ `StrategyBuilderCatalog`)

| Backend JSON (`snake_case`) | Type | Frontend TS (`camelCase`) | Notes |
|---|---|---|---|
| `indicators` | `list[BuilderIndicatorSpecOut]` | `indicators`: `BuilderIndicatorSpec[]` | `type`, `label`, `help_topic_id`, `params_schema`, `outputs`, `warmup_formula_desc` |
| `operators` | `list[BuilderOperatorSpecOut]` | `operators`: `BuilderOperatorSpec[]` | `op`, `label`, `category` (`"logical" \| "comparison" \| "temporal"`), `help_topic_id`, `arity` |
| `timeframes` | `list[str]` | `timeframes`: `string[]` | `["M5", "M15", "M30", "H1", "H4", "D1"]` |
| `limits` | `{ max_indicators: int, max_ast_depth: int, max_ast_nodes: int, max_lookback_offset: int }` | `limits`: `BuilderLimits` | Locked defaults: `12`, `6`, `64`, `50` |
| `blueprints` | `list[StarterBlueprintOut]` | `blueprints`: `StarterBlueprint[]` | The 5 Phase 1 blueprints (`key`, `name`, `description`, `market_regime`, `recommended_symbols`, `recommended_timeframe`, `rationale`, `definition`, `risk_config`, `execution_guards`) |

#### 2) `POST /api/v1/strategies/builder/validate` (`ValidateDslIn` → `ValidateDslOut` ↔ `StrategyDslValidation`)

- **Request:** `{ definition: StrategyDefinitionIn, risk_config: RiskConfigIn, execution_guards: ExecutionGuardsIn }`
- **Response (`ok(...)`):**
  - `valid`: `bool` ↔ `valid`: `boolean`
  - `warmup_bars`: `int` ↔ `warmupBars`: `number`
  - `definition_sha256`: `str | null` ↔ `definitionSha256`: `string | null`
  - `node_count`: `int` ↔ `nodeCount`: `number`
  - `ast_depth`: `int` ↔ `astDepth`: `number`
  - `warnings`: `list[str]` ↔ `warnings`: `string[]` (e.g., `max_spread_to_sl_ratio > 0.15`, missing `short_entry`, high `warmup_bars` warning)
  - `errors`: `list[{ path: str, code: str, message: str }]` ↔ `errors`: `DslValidationIssue[]`
  - `rule_summary_en`: `str` ↔ `ruleSummaryEn`: `string`
  - `rule_summary_es`: `str` ↔ `ruleSummaryEs`: `string`

#### 3) `POST /api/v1/strategies` & `POST /api/v1/strategies/{strategy_id}/versions` (Backward-Compatible Extensions)

- `CreateStrategyIn` (existing schema in `strategies_service/adapters/inbound/http/schemas.py`) keeps `template_key: str | None = None` (required when `kind == "template"`, `null` when `kind == "custom_dsl"`) and adds optional `kind: "template" | "custom_dsl" = "template"`, `blueprint_key: str | None = null`, `definition: StrategyDefinitionIn | None = null`, `risk_config: RiskConfigIn | dict[str, Any] | null = null`, `execution_guards: ExecutionGuardsIn | dict[str, Any] | null = null`. When `kind == "custom_dsl"`, `definition` is required (validated via `StrategyAstValidator`, automatically creating `version_number = 1`).
- `AddVersionIn` (existing schema on `POST /api/v1/strategies/{strategy_id}/versions`) accepts `definition: StrategyDefinitionIn | None = null` (required when parent `UserStrategy.kind == "custom_dsl"`), optional `risk_config`, `execution_guards`, and `notes: str | None`, creating immutable `version_number = vN+1` with recomputed `warmup_bars` and `definition_sha256`.
- `StrategyOut` preserves `id`, `name`, `template_key` (`str | null`), `description`, `active_version: int`, `created_at`, `updated_at`, and adds `kind`, `blueprint_key`, `active_version_id`.
- `StrategyVersionOut` preserves `id`, `strategy_id`, `version_number: int`, `template_key` (`str | null`), `params`, `causality_mode`, `notes`, `created_at`, `risk_config`, `execution_guards`, and adds `definition`, `definition_sha256`, `warmup_bars`, `last_rigor_run_id`.
- `CausalSignalOut` preserves existing fields and exposes `exit_long: bool = False` and `exit_short: bool = False` (plus `context` mirror keys) for `backtester` (`010`) and `execution` (`003`) parity.

#### 4) `POST /api/v1/strategies/{strategy_id}/versions/{version_id}/promotion-readiness` (`PromotionReadinessOut` ↔ `PromotionReadiness`)

- Checks `backtester` (`010`) via `BacktesterGateway` port for the latest completed run matching `(strategy_id, version_id, definition_sha256)` (or explicit optional `run_id` query/body param).
- **Response (`ok(...)`):**
  - `strategy_id`: `str` ↔ `strategyId`: `string`
  - `version_id`: `str` ↔ `versionId`: `string`
  - `definition_sha256`: `str | null` ↔ `definitionSha256`: `string | null`
  - `matched_run_id`: `str | null` ↔ `matchedRunId`: `string | null`
  - `paper_ready`: `bool` ↔ `paperReady`: `boolean`
  - `live_ready`: `bool` ↔ `liveReady`: `boolean` (requires `paper_ready` + Spec `003` paper-trade gate status)
  - `checks`: `list[{ key: str, label: str, passed: bool, detail: str }]` ↔ `checks`: `PromotionGateCheck[]` (`data_integrity_passed`, `validation_mode_non_single`, `benchmark_suite_present`, `cost_sensitivity_1_5x_tested`, `definition_sha256_match`)
  - `blocking_reasons`: `list[str]` ↔ `blockingReasons`: `string[]`

#### 5) `backtester` (`010`) & `execution` (`003`) Parity Contract

- `POST /api/v1/backtester/runs` already accepts `strategy_id`, `strategy_version_id`, `risk_config`, `execution_guards`, and `validation_config`. When `strategy_version` has `kind == "custom_dsl"`, `backtester` fetches the immutable `StrategyVersion.definition` via `StrategyCatalogGateway`, merges any run-level `risk_config`/`execution_guards` overrides, executes `CausalDslEvaluator` inside `advance()` (honoring `exit_long` / `exit_short` at bar `t` open with `exit_reason="SIGNAL"` and `exit`-before-`entry` same-bar precedence), and sets `BacktestRunSummary.template_key` to `null` (or `"custom_dsl"` where a non-null string label is required, with `strategy_id` + `strategy_version_id` as canonical identity).
- `POST /api/v1/execution/deployments` (`003`) rejects activating `paper` or `live` for a `custom_dsl` `StrategyVersion` unless `promotion-readiness` returns `paper_ready == true` (and `003` `Mandate` + paper-trade gate pass for `live`).

### 6.5 Data & Security (`strategies_db`)

- `user_strategies`: indexed by `(user_id, created_at desc)`, `(user_id, kind, updated_at desc)`.
- `strategy_versions`: indexed by `(user_id, strategy_id, version_number)` (unique), `(user_id, id)` (unique), `(user_id, definition_sha256)`. Versions are strictly append-only/immutable once created; modifying a rule creates `version_number = vN+1` so historical `BacktestRun` and `Deployment` references can never drift silently.
- All endpoints verify JWT `user_id` and return `404 NOT_FOUND` on unknown or cross-tenant IDs.
- Mutations (`create_strategy`, `create_version`, `promotion_readiness`) emit `audit_events` ([009](../009-observability-and-audit-trail/design.md)) with `definition_sha256` and `request_id`.

## 7. Locked Decisions & Phase 1 Roadmap

1. **Phase 1 Rollout Scope (Decided):**
   - Implement the **full 10-indicator engine** and ship all **5 Starter Blueprints** (`ema_pullback_rsi`, `donchian_atr_breakout`, `bb_adx_mean_reversion`, `mtf_ema_bias_entry`, `session_sweep_reversal`) together in Phase 1, starting end-to-end acceptance backtests with `ema_pullback_rsi`.
2. **Mandatory `promotion-readiness` Thresholds for `custom_dsl` → `paper` (Decided):**
   - Hard-require: completed `BacktestRun` matching `(strategy_id, version_id, definition_sha256)` + `DataIntegrityReport.passed == true` + `validation_mode in {"is_oos_split", "train_val_test", "walk_forward"}` with `PeriodStabilityReport` present + `BenchmarkSuite` present + `CostSensitivityReport` (`>= 1.5x` friction point tested).
   - For `live` promotion (`003`), Spec `003` paper-trade gate (`min_paper_trades >= 10`, zero unresolved `BookMismatch`) + immutable signed `Mandate` + `HALT` remain mandatory.
3. **Rule Summary Localization (Decided):**
   - Generate deterministic template-based `rule_summary_en` and `rule_summary_es` from the AST in `strategies` backend (zero LLM dependency) so audit logs and UI previews always agree.

## 8. Done when

1. `StrategyAstValidator` rejects unknown indicators/operators, negative offsets, `HigherTimeframeEMA` where `htf <= base_timeframe`, `SessionRangeBox` with `session_start_utc == session_end_utc` or `base_timeframe == "D1"`, depth `> 6`, nodes `> 64`, and cycles with structured `422` field paths, and computes exact recursive `warmup_bars` (gated by `len(visible) >= strategy.warmup_bars` with zero double-counting).
2. Unit tests prove mathematical accuracy (SMA-seeded `EMA`/`HigherTimeframeEMA`/`MACD`, Wilder RMA `ATR`/`ADX`/`RSI` with flat-bar `50.0` rule, `ddof=0` `BollingerBands` with `middle == 0` guard, zero-ATR entry guard), **zero lookahead** for `HigherTimeframeEMA` (`h.close_time <= bar[k].close_time`) and `SessionRangeBox` (`is_ready == 0` inside active session or `box_bars == 0`), truncation parity (`eval(bars[:k+1]) == eval(full_bars)[:k+1]` at `k`), and `exit`-before-`entry` same-bar precedence.
3. All 5 Phase 1 starter blueprints (`ema_pullback_rsi`, `donchian_atr_breakout`, `bb_adx_mean_reversion`, `mtf_ema_bias_entry`, `session_sweep_reversal`) validate cleanly, compute `warmup_bars`, and run end-to-end through `backtester` (`010`)—including `long_exit` / `short_exit` `exit_reason="SIGNAL"` execution at bar `t` open—with `DataIntegrityReport`, `BenchmarkSuite`, `CostSensitivityReport`, `PeriodStabilityReport`, and exact `Decimal` reconciliation.
4. `execution` (`003`) runs the exact same `CausalDslEvaluator` in `paper` and `live` via `StrategySource`, enforces `promotion-readiness` (`010` rigor gate + `003` `Mandate` + `HALT`), and returns `404` for cross-tenant `strategy_id` / `version_id` access.
5. `test_architecture.py`, `test_no_fake_data_guard.py`, and Ruff pass across `strategies`, `backtester`, and `execution` with zero `eval()`/`exec()` usage.

---

## 9. Spec 014 v2 Addendum — Causal Market Structure/SMC Primitives & Portable Configuration Export

Added in response to the 2025–2026 quantitative & SMC/ICT research audit (`trading-ai-lab/research/`):

1. **Four New Zero-Lookahead Causal Indicators (`domain/indicators.py` & `domain/dsl.py`):**
   - `SwingPivotStructure(left_bars: 3..20, right_lag: 2..10)` → `last_swing_high`, `last_swing_low`, `trend_state`, `bos_confirmed`, `choch_confirmed` (warmup `left_bars + right_lag + 1`). Pivots at `p = k - right_lag` are only confirmed once `right_lag` closed bars have elapsed (`0` lookahead).
   - `FairValueGap(min_body_atr: 0.2..3.0, max_age_bars: 5..100, atr_period: 5..50)` → `bull_top`, `bull_mid`, `bull_bottom`, `bull_active`, `bear_top`, `bear_mid`, `bear_bottom`, `bear_active` (warmup `max(atr_period + 1, 3)`). Tracks persistent 3-candle unmitigated zones with ATR displacement gating and TTL/close-through invalidation.
   - `SessionVWAP(session_start_utc: 0..23)` → `vwap`, `upper_1sd`, `lower_1sd`, `z_distance` (warmup `max(12, ceil(24h / tf_hours))`; rejected on `D1`).
   - `AtrPercentileRegime(atr_period: 5..50, rank_window: 20..500)` → `percentile`, `atr_ratio` (warmup `atr_period + rank_window`).
2. **Two New Starter Blueprints (`domain/blueprints.py`, total 7):**
   - `smc_bos_fvg_pullback` (*SMC Causal BOS + FVG Mitigation + Volatility Regime*)
   - `vwap_adx_exhaustion_reversion` (*Session VWAP + ADX Exhaustion Mean Reversion*)
3. **Portable Configuration Export (`GET /api/v1/strategies/{strategy_id}/versions/{version_id}/export`):**
   - Returns `StrategyConfigExportOut` (`export_schema_version=1`, `exported_at`, `strategy`, `version`, `rule_summary_en`, `rule_summary_es`) for both `custom_dsl` and `template` versions, enforcing `user_id` multi-tenant `404` isolation and emitting Spec `009` `strategies.strategy_exported` audit events.
