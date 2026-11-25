# 003 — Strategy → backtest → paper → live bot (design)

- **Status:** approved
- **Date:** 2026-11-23 (updated and approved 2026-11-25)
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/003-strategies-ui/design.md`
- **Services touched:** new `strategies` (8006, `strategies_db`), `backtester` (8007, `backtester_db`), `execution` (8008, `execution_db`); `mt5-bridge` (8005, command channel & market-data intake + DST `ZoneConverter`); `journal` (auto-ingests live fills via existing `002` path)
- **Depends on:** 001 (`auth`, `journal`, `analytics`, `mt5`), 002 (`mt5-bridge`, `TradingJournalBridge.mq5`)
- **Decision record:** [ADR 0005](../../docs/adr/0005-spec003-engine-and-ea-commands.md)

## 1. Intent

A trader (or the owner) selects or versions a strategy, backtests it on historical candles, runs it on paper in real time on live market ticks, and — only after passing explicit promotion gates and signing an immutable risk `Mandate` — deploys it on an MT5 account with real money, using the exact same strategy execution path throughout.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Versioned strategies (`strategies`):** catalog of curated code strategies + per-user `Strategy` / `StrategyVersion` definitions with JSON-schema-validated parameters.
- **Causal backtesting (`backtester`):** async worker runs with distributed lease lock, spread/commission/slippage model, **pessimistic intra-bar SL-before-TP resolution** with explicit `ambiguous_bars_count`, independent `Decimal` accounting reconciliation, equity curve, standard KPIs (`analytics`-compatible + Sharpe, Sortino, Calmar, CAGR, Ulcer Index, VaR/CVaR), and trades log.
- **Unified paper & live execution (`execution`):** single `advance()` decision coordinator running identical strategy logic against simulated paper fills (real live ticks/candles) and live `BrokerGateway` (MT5 EA bridge first, IBKR `ib_async` later).
- **Promotion gate (`paper → live`):** requires minimum closed paper trades (`>= 10` default, configurable per deployment with explicit override flag) or paper duration, zero unresolved `BookMismatch` alerts, and explicit user confirmation creating an immutable `Mandate`.
- **Immutable `Mandate` & risk guard:** `max_daily_loss_usd`, `max_position_lots`, `max_open_positions`, `allowed_symbols`, `expires_at` (max 30 days), bound `account_ref` + `expected_trade_mode` (`demo|real`), 3-step lot-step & `reduce-only` normalizer emitting auditable `ClampEvent`s.
- **Global kill switch (`HALT`):** atomic per-user (and deployment-level) kill switch in MongoDB (`execution_db`) that blocks every new order immediately and queues hedging-safe `CLOSE_POSITION` (`position=ticket`) commands independently of strategy code.
- **Broker capability & data-quality transparency:** declarative `BrokerCapabilities` (`native|simulated|unsupported` per order type, `hedging_mode`, `close_by_ticket_required`) and `CircuitBreaker` + `data_quality.is_stale` fail-closed protection on market feeds.
- **Hash-chained execution audit & reconciliation:** `SessionRecord` SHA-256 ledger per cycle and periodic `reconcile()` against broker positions (`BookMismatch` auto-halts on divergence).
- **Real-time quote stream:** delta WebSocket feed (`QuoteServer` pattern: snapshot on connect + `_tick_changed` + `spread_points`) for UI and paper trading.

**Non-goals** — visual drag-and-drop strategy builder, arbitrary end-user Python/AST execution (deferred to `006` / sandboxed runner), strategy marketplace, copy-trading, multi-broker IBKR adapter in `003` v1 (`ib_async` plugs in later behind `BrokerGateway`).

**Anti-goals** — backtest and live running different strategy logic; optimistic intra-bar TP-before-SL fills masked as certainty; placing any live order without risk checks or stale-data check; automatic blind order retries on HTTP `ReadTimeout` or `TRADE_RETCODE_TIMEOUT`/`CONNECTION`; sending un-ticketed opposite orders on MT5 hedging accounts; sending `paper` or test commands to a `real` MT5 account; pulling copyleft/AGPL/Commons-Clause dependencies (`backtesting.py`, `backtrader`, `lumibot`, `vectorbt`) or bloated plotting/scraping stacks (`quantstats`/`yfinance`/`matplotlib`) into production services.

## 3. Constraints

- **Same strategy code across modes:** `Strategy.on_bar(CausalMarketView, open_positions, equity) -> list[OrderIntent]` is the single interface driven by `advance()` in backtest, paper, and live (`ai-hedge-fund` + `valuecell` pattern; `CausalMarketView` exposes `[:i+1]` strictly).
- **MT5 Hedging rule:** closing or flattening on MT5 hedging accounts MUST send `CLOSE_POSITION` targeting `position_ticket` (`position=ticket` in MQL5 `OrderSend`), never an opposite `OPEN_MARKET`.
- **Fail-closed order guard & no blind retries:** missing/expired `Mandate`, active `HALT`, `data_quality.is_stale`, missing `trade_mode` match, or ambiguous `ReadTimeout` / `TRADE_RETCODE_TIMEOUT (10012)` / `TRADE_RETCODE_CONNECTION (10031)` halts/rejects and reconciles via broker position snapshot before any further mutation.
- **Idempotency end-to-end:** commands use `command_id` + MQL5 `(magic, comment="TB:<short_id>")`; the EA checks `PositionsTotal()`, `OrdersTotal()`, and recent `HistoryDealsTotal()` before `OrderSend` and after any timeout.
- **No fake data & no broker passwords:** real historical/live MT5 or uploaded CSV/Parquet candles only; `test_no_fake_data_guard.py` and per-service `test_architecture.py` stay green; never store broker passwords (`ADR 0002`).
- **Hexagonal rule, `user_id` isolation on every collection/query, English-only code/API, SaaS-compatible licenses only.**

## 4. Research & Lab Benchmark Summary

Full evaluation log: [`docs/integrations/README.md`](../../docs/integrations/README.md), teardowns in `../trading-ai-lab/docs/repos/`, and isolated benchmark in `../trading-ai-lab/experiments/spec003_engine_eval/` (`benchmark_results.json`, `README.md`).

| Candidate | License | Lab Benchmark / Audit Finding | Verdict |
|---|---|---|---|
| Clean-room Python `advance()` engine | Own code (patterns from MIT/Apache-2.0 refs) | 0.044 s import, 32.0 MB RSS across 10 multi-tenant runs, **178.8 ms** (10k M15 bars, precomputed causal) / 896 ms (50k bars), **100% pessimistic SL-before-TP + ambiguity flag**, native `Decimal` MT5 lots & async EA command state machine | **Adopted for `003` v1** (`ADR 0005`) |
| `nautechsystems/nautilus_trader` `1.231.0` | LGPL-3.0 | 779.8 MB `site-packages` (111 `.pyd` files), 13.0 s cold / 1.39 s warm import, 208.4 MB RSS, 540–656 ms / 10k bars; **`adaptive=False` fills TP before SL optimistically**, and **`adaptive=True` still hits TP first when `High` is closer to `Open` than `Low`** without flagging intra-bar ambiguity; `TradingNode` stateful single-node cache fights multi-tenant horizontal polling | **Kept as optional future `BacktestEngine` / tick-L2 adapter behind ports** |
| `QuantConnect/Lean` | Apache-2.0 | >10 GB .NET + Python worker containers; heavy orchestration overhead for v1 | **Not adopted for v1** |
| `ranaroussi/quantstats` `0.0.86` | Apache-2.0 | 4.78 s import pulling `yfinance`, `curl_cffi`, `matplotlib`, `seaborn`, `scipy` | **Rejected as runtime dependency**; implement pure Python/`numpy`/`Decimal` risk metrics and cross-verify against `quantstats` in `trading-ai-lab` |
| `ib-api-reloaded/ib_async` | BSD-2-Clause | Async Python IBKR API | **Deferred to follow-up IBKR `BrokerGateway` adapter** |
| `backtesting.py` · `backtrader` · `vectorbt` · `lumibot` | AGPL-3.0 / GPL-3.0 / Commons Clause / GPL-3.0 | License-incompatible for commercial SaaS | **Rejected** (clean-room pattern inspiration only) |
| `ai-hedge-fund` · `Vibe-Trading` · `valuecell` · `daily_stock_analysis` · `metatrader-mcp-server` | MIT / Apache-2.0 | Clean architectural patterns (`advance()`, `Mandate`, `HALT`, `BookMismatch`, `ClampEvent`, 3-step normalizer, `CircuitBreaker`, `QuoteServer` WS) | **Adopted as clean-room design patterns** |

## 5. Approaches (Decision)

1. **Approach 1 (`NautilusTrader` core):** rejected for `003` v1 after empirical benchmarking (`208 MB` per worker process, optimistic bar SL/TP ordering defaults, `TradingNode` mismatch with MongoDB multi-tenant async EA polling).
2. **Approach 2 (Chosen — Clean-room hexagonal Python `advance()` engine):** implements `Strategy`, `CausalMarketView`, `SimulatedBarBroker`, `PaperBroker`, `Mandate`, `KillSwitch`, `OrderCommand`, `SessionRecord` ledger, and pure-math risk metrics behind `BacktestEngine`, `MarketDataSource`, `MarketDataFeed`, and `BrokerGateway` ports (`ADR 0005`).
3. **Approach 3 (`QuantConnect/Lean`):** rejected for v1 operational weight.

## 6. Design

- **`strategies` (port `8006`, `strategies_db`):**
  - Domain: `StrategyDefinition` (catalog id, code strategy key, name, description, param JSON schema, default params, supported timeframes), `UserStrategy` (`user_id`, `name`, `template_key`, `active_version_id`), `StrategyVersion` (`version`, `params`, `causality_mode="closed_bar"`).
  - Built-in v1 strategies (shared pure strategy registry reusable cleanly via service HTTP / domain contract): e.g. `ema_atr_trend` (EMA fast/slow crossover + ATR SL/TP) and `rsi_mean_reversion` (RSI bands + ATR SL/TP).
  - Endpoints: `GET /api/v1/strategies/catalog`, `POST/GET /api/v1/strategies`, `GET /api/v1/strategies/{id}`, `POST /api/v1/strategies/{id}/versions`, `GET /api/v1/strategies/{id}/versions`.
- **`backtester` (port `8007`, `backtester_db`):**
  - Domain: `Candle`, `CostModel` (`spread_points`, `commission_per_lot`, `slippage_points`), `BacktestRun` (`status: queued|running|completed|failed`, `lease_owner`, `lease_expires_at`, `progress_pct`, `ambiguous_bars_count`, `reconciliation_ok`, `kpis`, `equity_curve`, `trades`).
  - Ports: `MarketDataSource` (adapters: `BridgeCandlesHttpSource` reading candles synced via `mt5-bridge`, `Mt5RatesHttpSource` for admin/owner `mt5` `/rates`, `CsvOhlcvUploadSource` / in-memory), `StrategyCatalogGateway`, `BacktestEngine`.
  - Endpoints: `POST /api/v1/backtester/runs`, `GET /api/v1/backtester/runs`, `GET /api/v1/backtester/runs/{id}`, `GET /api/v1/backtester/runs/{id}/trades`, `POST /api/v1/backtester/candles/import` (CSV OHLCV upload per user for backtests without vendor redistribution).
- **`execution` (port `8008`, `execution_db`):**
  - Domain: `Deployment` (`mode: paper|live`, `status: paused|running|reconciling|halted`, `strategy_id`, `strategy_version_id`, `account_ref`, `expected_trade_mode`, `promotion_gate`), immutable `Mandate` (`max_daily_loss_usd`, `max_position_lots`, `max_open_positions`, `allowed_symbols`, `expires_at`, `consent_token_sha256`, `account_ref`, `expected_trade_mode`), `OrderCommand` (`PENDING -> LEASED -> ACKED_DONE | ACKED_REJECTED | AMBIGUOUS_TIMEOUT | EXPIRED`), `ClampEvent`, `SessionRecord` (SHA-256 chain), `BookMismatch`, `KillSwitch` (`halted`, `reason`, `triggered_at`, scope user/deployment).
  - Ports: `BrokerGateway` (exposes `BrokerCapabilities`; `PaperBrokerGateway` simulates fills from live quotes/candles with `Decimal` tracking; `Mt5BridgeBrokerGateway` enqueues commands to `mt5-bridge`), `MarketDataFeed` (protected by `CircuitBreaker` + `data_quality` staleness metadata), `StrategySource`, `JournalGateway`.
  - Endpoints: `POST/GET /api/v1/execution/deployments`, `GET /api/v1/execution/deployments/{id}`, `POST /.../start-paper`, `POST /.../pause`, `POST /.../promote-live` (validates gate + creates immutable `Mandate`), `POST /.../step` (deterministic cycle tick / worker step), `GET /.../events` (`ClampEvent` + `OrderCommand` + `BookMismatch` + `SessionRecord`), `POST /api/v1/execution/kill-switch/halt`, `POST /api/v1/execution/kill-switch/resume`, `GET /api/v1/execution/kill-switch`, `WS /api/v1/execution/ws/quotes` (delta `QuoteServer` feed).
- **`mt5-bridge` (port `8005`, `bridge_db`) + `TradingJournalBridge.mq5`:**
  - Extend `HeartbeatIn` / `BrokerAccount`: optional `trade_mode` (`demo|contest|real`), `margin_mode` (`hedging|netting`), `broker_timezone` (DST-aware `ZoneConverter`).
  - Add market/position ingest (EA auth): `POST /api/v1/mt5-bridge/ingest/market` (closed OHLCV candles + live bid/ask/spread_points + symbol specs), `POST /api/v1/mt5-bridge/ingest/positions` (open positions snapshot for `BookMismatch` reconciliation), `GET /api/v1/mt5-bridge/candles` (JWT user-scoped read for `backtester`/`execution`/UI), `GET /api/v1/mt5-bridge/quotes` (JWT latest quotes + `data_quality`).
  - Add command channel:
    - Service-key (`X-Service-Key` from `execution`): `POST /api/v1/mt5-bridge/commands` (enqueues validated `OPEN_MARKET`, `CLOSE_POSITION(position_ticket)`, `MODIFY_SL_TP`, `FLATTEN_ALL`), `GET /api/v1/mt5-bridge/commands/{id}` (status tracking).
    - EA-facing (`Bearer <ingest token>`): `GET /api/v1/mt5-bridge/commands/next?account_login=...&server=...` (leases next pending non-expired command), `POST /api/v1/mt5-bridge/commands/{id}/ack` (reports `status: done|rejected|ambiguous`, `retcode`, `deal_ticket`, `position_ticket`, `fill_price`, `message` mapped from `TRADE_RETCODE_*`).
  - EA (`TradingJournalBridge.mq5`): adaptive timer (`1–2s` when `command_poll_interval_seconds` returned by heartbeat/command response indicates active live deployment, `60s` when idle), `WebRequest` GET/POST, `IsOrderAlreadyProcessed(magic, comment)` idempotency scan, `position=ticket` close on hedging accounts, auto-detected `filling_mode` bitmask, closed-candle + tick push.

## 7. Decisions (formerly Open Questions)

- **Engine choice:** Clean-room Python `advance()` engine (`Approach 2`, `ADR 0005`).
- **Markets v1:** MT5 FX/CFDs/Metals via `mt5-bridge` first; `BrokerGateway` + `BrokerCapabilities` stays ready for IBKR (`ib_async`).
- **Strategy authoring v1:** Code-based curated strategies + validated user-editable parameters (`strategies` service); arbitrary user formulas/AST deferred to `006`.
- **Market data v1:** User's own MT5 EA market push (`POST /ingest/market`) + owner local `mt5 /rates` + user CSV/Parquet OHLCV import (`$0/mo`, zero redistribution violation); commercial vendor adapter deferred to v2.
- **EA command channel:** Adaptive `WebRequest` short-polling (`1–2s` armed / `60s` idle) with `command_id` + `(magic, comment)` idempotency, `TRADE_RETCODE_*` mapping, fail-closed `ReadTimeout` reconciliation, and `trade_mode`/`margin_mode` heartbeat binding.
- **Promotion gate defaults:** `min_paper_trades = 10` (configurable down to `1` for demo verification, never `< 1` unless explicit `override_gate=true` confirmation recorded in audit log), zero unresolved `BookMismatch`, explicit user confirmation creating immutable `Mandate` (`expires_at <= 30 days`).

## 8. Done when

1. A sample strategy (`ema_atr_trend`) backtests cleanly in `backtester` with pessimistic SL/TP handling, ambiguous bar counter, `Decimal` reconciliation, and full risk KPIs.
2. The exact same strategy `on_bar(CausalMarketView, ...)` code runs in `execution` paper mode against live/replayed market ticks, passes the promotion gate, signs an immutable `Mandate`, and enqueues live commands through `mt5-bridge` (including hedging-safe `CLOSE_POSITION(position_ticket)` and `HALT` global kill switch flattening).
3. Cross-service acceptance suite (`auth` + `strategies` + `backtester` + `execution` + `mt5-bridge` + `journal`) verifies multi-tenant `user_id` isolation, `ReadTimeout`/`AMBIGUOUS_TIMEOUT` fail-closed halt, `BookMismatch` detection, `ClampEvent` logging, and `TradingJournalBridge.mq5` contract tests pass with Ruff & `test_architecture.py` & `test_no_fake_data_guard.py` green.
