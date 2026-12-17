# 012 — History-to-Strategy Draft Extraction, Counterfactual Replay & AI Explainer (design)

- **Status:** draft
- **Date:** 2026-12-17
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/012-history-strategy-draft-ui/design.md`
- **Services touched:** `strategies` (extraction, fingerprinting, `UserStrategy` draft, grounded AI explainer), `backtester` (counterfactual & OOS replay), `journal` (read historical closed trades), `analytics` (real history KPIs), `mt5` (historical candles via `MarketDataSource`)
- **Depends on:** [001](../001-service-migration/design.md) (`journal`, `analytics`), [003](../003-strategy-backtest-live/design.md) (`strategies`, `backtester`), [004](../004-ai-journal/design.md) (`EvidenceStore` & numeric grounding), [010](../010-backtest-rigor-and-trade-inspector/design.md) (`Decimal` risk model, curated templates, IS/OOS validation)

## 1. Intent

Traders with imported or MT5-synced history often ask: *"Can I turn my past trades into a systematic strategy draft, see what parts of my trading are rules vs intuition, and compare how a disciplined rule-based draft would have performed over the same period?"* This spec extracts a deterministic, lookahead-free behavioral and market-context fingerprint from real `journal` trades, builds an editable `UserStrategy` draft with a grounded AI explanation (zero hallucinated numbers), and runs an honest counterfactual replay in `backtester` paired with mandatory in-sample bias warnings and one-click Out-of-Sample verification.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Deterministic lookahead-free trade fingerprinting:** join `journal` closed trades with historical candles strictly aligned to the most recently closed bar `bar[k-1]` satisfying `(bar[k-1].time + tf_delta) <= trade.open_time`:
  - Symbol and inferred/selected timeframe grouping.
  - 24-hour UTC session histogram.
  - Directional bias (`long_pct`, `short_pct`, directional PnL & win-rate split).
  - Holding-duration quartiles (`p25`, `p50`, `p75`, `p90`) split by winning vs losing trades.
  - Realized SL/TP attachment rate, median SL/TP distance, and realized R-multiples (when SL exists).
  - Entry-bar indicator context computed strictly on `bar[k-1]` (`EMA` trend alignment, `RSI` bucket, `ATR` percentile volatility regime).
  - Deterministic template affinity scoring against `010` curated templates (`ema_atr_trend`, `rsi_mean_reversion`, `london_ny_breakout_rr`).
- **Sample-size guardrails:**
  - `N < 20`: `sample_tier = "insufficient"` — emit explicit insufficient-sample warning; block high-confidence rule claims.
  - `20 <= N <= 49`: `sample_tier = "small_caution"` — emit small-sample caution banner.
  - `N >= 50`: `sample_tier = "sufficient"`.
- **Grounded AI explainer (`EvidenceStore` pattern from [004](../004-ai-journal/design.md)):**
  - Explicitly separates **quantifiable rules** (session hours, symbol, direction filter, SL/TP/RR, EMA/RSI/ATR condition) from **discretionary / non-quantifiable behaviors** (manual early exits, news avoidance, variable sizing intuition), reporting `quantifiability_score` (`0.00..1.00` or `0..100`).
  - Every numeric figure in AI prose is validated against `EvidenceStore` before persistence (deterministic fallback narrative if LLM fails grounding or is disabled).
- **Editable `UserStrategy` draft:** persist an editable `UserStrategy` (`status: "draft"`, `origin: "extracted_from_history"`, `extraction_id`) pre-filled from the fingerprint + top-affinity template.
- **Counterfactual & Out-of-Sample replay in `backtester`:**
  - Execute the `UserStrategy` draft on the exact `[date_from, date_to]` historical window and return a side-by-side comparison (`Real History vs Strategy Draft`: Net PnL, Win Rate, Avg RR, Max Drawdown, Trade Count, overlaid equity curves).
  - Attach a mandatory non-dismissible `in_sample_bias_warning` and explicit `counterfactual_disclosures` (spread/swap assumptions, closed-bar execution, omitted discretionary vetoes).
  - Provide a one-click **"Run Out-of-Sample Replay"** endpoint (`POST .../oos-replay`) validating the draft on a held-out / forward non-overlapping window.

**Non-goals**
- Training black-box ML/neural models over trade history (covered in [006](../006-ml-strategy-lab/design.md)).
- Auto-promoting extracted drafts directly to live `execution` without [003](../003-strategy-backtest-live/design.md) paper-trading gates.
- Claiming or guaranteeing future alpha from in-sample counterfactual backtests.

**Anti-goals**
- Lookahead leakage when computing entry indicator context (reading `bar[k]` whose close is *after* `trade.open_time`).
- Allowing an LLM to invent PnL, win rate, RR, or trade counts not backed by `EvidenceStore`.
- Presenting counterfactual in-sample replay as unbiased out-of-sample performance without a prominent non-dismissible `in_sample_bias_warning`.
- Reading `journal_db` or `backtester_db` directly from `strategies` instead of calling their HTTP APIs.

## 3. Constraints

- **Hexagonal & service boundaries (`.agents/rules/architecture.md`):** `strategies` orchestrates extraction and calls `journal`, `analytics`, `mt5`/`MarketDataSource`, and `backtester` exclusively via `application/ports/` HTTP gateways.
- **Multi-tenancy (`.agents/rules/security.md`):** All extractions, drafts, and replay links filter strictly by `user_id`; cross-tenant IDs return `404 NOT_FOUND`.
- **Real data only:** If historical candles for `(symbol, timeframe, date_from..date_to)` are unavailable, mark candle-dependent indicator context `unavailable` cleanly rather than generating synthetic bars.
- **Numeric grounding (`004`):** AI narrative runs through `audit_narrative_numeric_grounding(narrative, evidence_store)` and rejects/falls back on any ungrounded numeric claim.
- **SaaS-safe licenses & English-only contracts:** All code, DTOs, error codes, and AI prompt templates in English; LLM adapter behind a port so providers can be swapped cleanly.

## 4. Research

| Pattern / Reference | Source | Fit | Verdict |
|---|---|---|---|
| `EvidenceStore` & `audit_narrative_numeric_grounding` | [004](../004-ai-journal/design.md) (`FinRobot` / `TradingAgents` Apache-2.0 pattern) | Prevents LLM numeric hallucinations in strategy explanations | **Adopted** |
| Closed-bar causality `bar[k-1]` | [003](../003-strategy-backtest-live/design.md), [010](../010-backtest-rigor-and-trade-inspector/design.md) | Guarantees zero lookahead when reconstructing trade entry regime | **Adopted** |

## 5. Approaches

1. **Deterministic extractor + `EvidenceStore`-grounded AI explainer inside `strategies`, delegating simulation to `backtester` (Chosen):**
   - *Pros:* Extraction works deterministically even without an LLM key; `backtester` parity guarantees `010` `Decimal` accounting and spread/swap realism; clean ownership of `UserStrategy`.
   - *Cons:* Requires cross-service HTTP orchestration (`strategies -> journal/analytics/mt5/backtester`).
2. **Pure LLM analysis over raw trade export:**
   - *Rejected:* Prone to arithmetic errors, prompt injection via deal comments, and lookahead mistakes.
3. **Place extraction inside `journal-ai`:**
   - *Rejected:* `UserStrategy` and `backtester` orchestration belong to `strategies`.

## 6. Design

### 6.1 Closed-Bar Causality Rule

Given a trade opened at `trade.open_time` (UTC) and candle series of duration `tf_delta` (where `bar.time` is candle open timestamp):

```python
# Strictly the latest bar already closed at or before trade entry:
(bar[k - 1].time + tf_delta) <= trade.open_time < (bar[k].time + tf_delta)
```

All `EMA`, `RSI`, and `ATR` percentile values attached to `trade` are computed exclusively from `bars[:k]` (`bar[k-1]` inclusive).

### 6.2 Domain Entities (`strategies_db.history_extractions`)

- **`TradeFingerprint`:** `symbol`, `timeframe`, `date_from`, `date_to`, `sample_size`, `sample_tier` (`insufficient | small_caution | sufficient`), `utc_hour_histogram` (`dict[int, int]`), `session_window_suggestion`, `directional_bias` (`long_count`, `short_count`, `long_win_rate`, `short_win_rate`, `long_pnl_usd`, `short_pnl_usd`), `holding_duration_quartiles` (`wins_sec`, `losses_sec`), `sl_tp_stats` (`sl_attached_pct`, `tp_attached_pct`, `median_sl_pips`, `median_rr`), `entry_context_summary` (`ema_aligned_pct`, `rsi_bucket_counts`, `atr_percentile_median`), `template_affinities` (ordered list of `{ template_id, score, matching_signals }` over `ema_atr_trend`, `rsi_mean_reversion`, `london_ny_breakout_rr`).
- **`QuantifiabilityReport`:** `quantifiability_score` (`Decimal` `0.00..1.00`), `quantifiable_rules: list[RuleItem]`, `discretionary_factors: list[DiscretionaryFactor]`.
- **`EvidenceStore`:** map of `evidence_id -> { metric_name, value, unit, source_service }` passed to `GroundedExplainerPort`.
- **`HistoryExtraction`:** `id`, `user_id`, `account_ref`, `fingerprint`, `quantifiability`, `evidence_store`, `ai_explanation` (`summary`, `evidence_refs`, `grounded: bool`, `fallback_used: bool`), `draft_strategy_id`, `counterfactual_run_id`, `oos_run_id`, `in_sample_bias_warning: str` (non-empty invariant), `created_at`.

### 6.3 Counterfactual & OOS Replay

- **Counterfactual comparison DTO (`Real History vs Strategy Draft`):**
  - `real_history`: `{ net_pnl_usd, win_rate, avg_rr, max_drawdown_pct, trade_count, equity_curve }`.
  - `strategy_draft`: `{ net_pnl_usd, win_rate, avg_rr, max_drawdown_pct, trade_count, avg_r, expectancy_r, sqn, equity_curve }` (produced by `010` `backtester`).
  - `in_sample_bias_warning`: mandatory string warning that parameters were derived from the same `[date_from, date_to]` trades and are optimistically biased until validated out-of-sample.
  - `counterfactual_disclosures`: list of explicit modeling differences (fixed/guard spread vs variable historical spread, swap schedule, closed-bar signal execution, absence of discretionary vetoes).
- **One-click OOS replay:** runs `draft_strategy_id` in `backtester` over a non-overlapping forward window (`[date_to + embargo_bars .. latest_available]` if subsequent market history exists, or an explicit chronological holdout split `[split_date .. date_to]`).

### 6.4 Endpoints (`strategies`)

| Method & Path | Purpose |
|---|---|
| `POST /api/v1/strategies/extractions` | Fingerprint `journal` trades + market `bar[k-1]` context, generate `UserStrategy` draft & grounded AI explanation |
| `GET /api/v1/strategies/extractions/{extraction_id}` | Fetch extraction, fingerprint, quantifiability breakdown, evidence store, and draft link |
| `POST /api/v1/strategies/extractions/{extraction_id}/counterfactual-replay` | Run `backtester` over exact historical window and return `Real History vs Strategy Draft` comparison |
| `POST /api/v1/strategies/extractions/{extraction_id}/oos-replay` | Run one-click Out-of-Sample replay in `backtester` over non-overlapping OOS window |

## 7. Decisions (recommended defaults locked 2026-12-17)

1. **OOS window default when history ends today:** Extract on the initial `70%` chronological In-Sample slice and reserve the final `30%` (after `embargo_bars`) for one-click **"Run Out-of-Sample Replay"** when OOS validation is enabled, or accept an explicit forward / alternate-symbol window when 100% of history is used for fingerprinting.
2. **`N < 20` behavior:** Still emit an editable `UserStrategy` draft preview gated by a prominent `insufficient_sample` warning, and display a strong statistical-caution confirmation before counterfactual replay (never claiming statistical significance).
3. **LLM provider & fallback:** Deterministic template summary runs offline out of the box when `LLM_API_KEY` is unset; production deployments optionally attach an OpenAI/Anthropic adapter behind `GroundedExplainerPort` validated by `audit_narrative_numeric_grounding` against `EvidenceStore`.

## 8. Done when

1. Unit tests verify strict closed-bar causality `(bar[k-1].time + tf_delta) <= trade.open_time` with zero future-bar indicator leakage.
2. Sample-size guardrails emit `insufficient` for `N < 20` and `small_caution` for `20 <= N <= 49`, and template affinity deterministically ranks `ema_atr_trend`, `rsi_mean_reversion`, and `london_ny_breakout_rr`.
3. `audit_narrative_numeric_grounding` rejects any LLM narrative containing numbers absent from `EvidenceStore` and falls back cleanly without crashing.
4. Counterfactual replay returns `Real History vs Strategy Draft` metrics, aligned equity curves, `counterfactual_disclosures`, and non-empty `in_sample_bias_warning`, and one-click OOS replay executes in `backtester`.
5. All endpoints enforce `user_id` isolation (`404` on cross-tenant IDs).
