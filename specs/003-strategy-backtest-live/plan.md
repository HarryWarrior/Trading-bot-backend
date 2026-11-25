# 003 — Strategy → backtest → paper → live bot Implementation Plan

**Goal:** Enable users to version curated strategies, run causal pessimistic backtests, trade live market feeds on paper, and promote strategies with an immutable `Mandate`, hedging-safe MT5 EA commands, hash-chained audit ledger, and global `HALT` kill switch.
**Architecture:** Three hexagonal microservices (`strategies` 8006, `backtester` 8007, `execution` 8008) copied from `services/_template`, plus command queue and market/position ingest on `mt5-bridge` (8005) and `TradingJournalBridge.mq5`. Clean-room Python `advance()` state machine shared across backtest, paper, and live (`ADR 0005`), per-`user_id` MongoDB isolation, no copyleft or `quantstats` runtime bloat.
**Tech Stack:** Python 3.12, FastAPI 0.104, Pydantic v2, Motor/PyMongo, httpx, numpy/pandas, WebSockets, MQL5, pytest + pytest-asyncio, Ruff.
**Spec:** `specs/003-strategy-backtest-live/design.md` (approved 2026-11-25, [ADR 0005](../../docs/adr/0005-spec003-engine-and-ea-commands.md))

## Global constraints

- Hexagonal rule: `adapters → application → domain` (verified by `test_architecture.py` in every service).
- Multi-tenancy: every document has `user_id`; every repository method filters by `user_id`; `404` for other users' resources.
- One contract: `trading_shared.envelope` (`ok`, `Page`, `build_pagination`, `page_params`), `AppError`, local HS256 JWT verification.
- No fake data (`tests/test_no_fake_data_guard.py`): zero `random` / `np.random` / hard-coded `10000` or `25000` literals in `services/` or `libs/`.
- Causality: `CausalMarketView[:i+1]` only; backtest fills pending T-1 intents at bar T open and resolves intra-bar SL/TP collisions pessimistically (`SL` before `TP`), counting `ambiguous_bars_count`.
- MT5 Hedging & Fail-Closed: closing positions targets `position=ticket`; `Mandate` is immutable (`@dataclass(frozen=True)`); `HALT` blocks all orders and flattens open positions; `ReadTimeout` / `TRADE_RETCODE_TIMEOUT` / `TRADE_RETCODE_CONNECTION` never auto-retry blindly (transition to `RECONCILING` / `HALT`); paper/demo accounts never receive live commands targeting `real`.
- English only in code, identifiers, docs, logs, and API messages.

## Review focus

- Same `Strategy.on_bar(CausalMarketView, ...)` executes in backtest, paper, and live (`T -> T+1`, zero lookahead).
- Intra-bar SL+TP collision resolves to SL on both bullish and bearish bars and increments `ambiguous_bars_count`.
- `Mandate` rejects expired mandates, disallowed symbols, daily loss breach, max open positions, and clamps oversized lots (`ClampEvent`) while permitting `reduce_only` closes.
- Global `HALT` blocks new entries immediately and queues `CLOSE_POSITION(position_ticket)` / `FLATTEN_ALL`.
- `AMBIGUOUS_TIMEOUT` / `ReadTimeout` transitions deployment to `reconciling` and raises `BookMismatch` on position divergence without retrying order placement.
- User B never sees or mutates User A's strategies, backtests, deployments, mandates, quotes, or commands.

---

### Task 1: Approved design baseline, ADR 0005, and integrations log

**Files:**
- Modify: `specs/003-strategy-backtest-live/design.md`, `docs/integrations/README.md`
- Create: `docs/adr/0005-spec003-engine-and-ea-commands.md`, `specs/003-strategy-backtest-live/plan.md`

**Interfaces:**
- Produces: approved Spec 003 design, ADR 0005 decision record, and executable plan.

- [x] **Step 1:** Update `design.md` with Phase 1 benchmark outcomes and set `Status: approved`.
- [x] **Step 2:** Write `docs/adr/0005-spec003-engine-and-ea-commands.md` and record 003 candidates in `docs/integrations/README.md`.
- [x] **Step 3:** Write this `plan.md`.
- [x] **Step 4:** Run `ruff check . && ruff format --check .` and `pytest tests/test_repository_hygiene.py tests/test_no_fake_data_guard.py -q` → PASS.
- [x] **Step 5:** Commit `docs(specs): approve spec 003 design, ADR 0005, and implementation plan`.

---

### Task 2: `strategies` service — causal strategy engine, catalog, and versioning API

**Files:**
- Create: `services/strategies/` (copied from `services/_template`, package `strategies_service`, port `8006`, DB `strategies_db`), including:
  - `domain/models.py` (`Bar`, `CausalMarketView`, `OpenPositionView`, `OrderAction`, `OrderIntent`, `Side`, `StrategyTemplate`, `UserStrategy`, `StrategyVersion`), `domain/catalog.py` (`ema_atr_trend`, `rsi_mean_reversion`, JSON param validation), `domain/errors.py`
  - `application/ports/strategy_repository.py`, `application/ports/clock.py`, `application/ports/ids.py`
  - `application/use_cases/{list_catalog.py,create_strategy.py,add_version.py,list_strategies.py,get_strategy.py,evaluate_version.py}`
  - `adapters/outbound/{mongo_strategy_repository.py,memory_strategy_repository.py,system_clock.py,uuid_ids.py}`
  - `adapters/inbound/http/{router.py,schemas.py,dependencies.py}`, `settings.py`, `bootstrap.py`, `main.py`, `Dockerfile`, `.env.example`, `README.md`
- Modify: `pyproject.toml` (`known-first-party`), `scripts/dev.ps1`, `AGENTS.md`
- Test: `services/strategies/tests/unit/{test_architecture.py,test_causality_and_catalog.py,test_use_cases.py}`, `services/strategies/tests/integration/test_strategies_api.py`

**Interfaces:**
- Produces:
  - `CausalMarketView(bars, end_idx)` (`len == end_idx + 1`, `.current`, `.bars(lookback)`, `.closes(lookback)`)
  - `OrderIntent(intent_id, symbol, action, side, volume_lots, sl, tp, position_ticket, reduce_only, reason)`
  - `evaluate_strategy(template_key: str, params: dict, view: CausalMarketView, open_positions: list[OpenPositionView]) -> list[OrderIntent]`
  - HTTP `/api/v1/strategies` (`GET /catalog`, `POST /`, `GET /`, `GET /{strategy_id}`, `POST /{strategy_id}/versions`, `GET /{strategy_id}/versions`, `POST /{strategy_id}/versions/{version_id}/evaluate`)

- [x] **Step 1:** Copy `services/_template` to `services/strategies`, rename identifiers/ports, register `strategies_service` in `pyproject.toml`, `scripts/dev.ps1`, and `AGENTS.md`, and install editable into `.venv`.
- [x] **Step 2:** Write failing unit tests `test_causality_and_catalog.py` (verifying `CausalMarketView` cannot read future bars `i+1`, invalid strategy params fail validation, `ema_atr_trend` and `rsi_mean_reversion` emit deterministic `OrderIntent`s including hedging `CLOSE_POSITION(position_ticket)`) and `test_use_cases.py` (multi-tenant isolation, duplicate name `409`, version increment).
- [x] **Step 3:** Run `pytest services/strategies/tests/unit -v` → FAIL (modules missing).
- [x] **Step 4:** Implement `domain/`, `application/`, `adapters/`, `bootstrap.py`, `main.py` with `trading_shared` envelope/auth/errors and Mongo indexes on `(user_id, name)` and `(user_id, strategy_id, version_number)`.
- [x] **Step 5:** Write and run `test_strategies_api.py` (TestClient + real MongoDB throwaway DB) + `test_architecture.py` + Ruff → PASS.
- [x] **Step 6:** Commit `feat(strategies): strategy catalog, causal views, and versioning API`.

---

### Task 3: `mt5-bridge` — command queue, market/position ingest, DST timezone, and EA v2

**Files:**
- Create: `services/mt5-bridge/src/mt5_bridge_service/domain/{time.py,market.py,command.py}`, `.../application/ports/{markets.py,commands.py}`, `.../application/use_cases/{ingest_market.py,list_candles.py,list_quotes.py,ingest_positions.py,list_positions.py,enqueue_command.py,lease_next_command.py,ack_command.py}`, `.../adapters/outbound/{mongo_markets.py,mongo_commands.py}`
- Modify: `services/mt5-bridge/src/mt5_bridge_service/domain/{account.py,errors.py}`, `.../adapters/outbound/mongo_accounts.py`, `.../adapters/inbound/http/{router.py,schemas.py}`, `.../bootstrap.py`, `services/mt5-bridge/ea/TradingJournalBridge.mq5`, `services/mt5-bridge/ea/README.md`, `services/mt5-bridge/ea/sample_payloads/`
- Test: `services/mt5-bridge/tests/unit/{test_command_lifecycle.py,test_market_ingest.py,test_time_zone.py,test_ea_contract.py}`, `services/mt5-bridge/tests/integration/test_bridge_commands_api.py`

**Interfaces:**
- Consumes: `IngestToken` bearer auth, `_require_service_key` (`X-Service-Key`).
- Produces:
  - Extended `HeartbeatIn` (`trade_mode: Literal["demo","contest","real"] | None`, `margin_mode: Literal["hedging","netting"] | None`, `broker_timezone: str | None`) and `HeartbeatOut` / response including `command_poll_interval_seconds: int` (`2` when armed live, `60` idle).
  - `BrokerCommand(id, user_id, account_ref, command_id, deployment_id, action: OPEN_MARKET|CLOSE_POSITION|MODIFY_SL_TP|FLATTEN_ALL, symbol, side, volume_lots, sl, tp, position_ticket, magic, comment, status, retcode, deal_ticket, fill_price, lease_expires_at, expires_at)`.
  - `TRADE_RETCODE_*` domain classifier (`FILLED`, `AMBIGUOUS`, `PRICE_MOVED`, `TERMINAL_REJECT`).
  - EA endpoints: `POST /ingest/market`, `POST /ingest/positions`, `GET /commands/next`, `POST /commands/{id}/ack`.
  - User endpoints (JWT): `GET /candles`, `GET /quotes`, `GET /positions`, `GET /commands`.
  - Service-key endpoints (`X-Service-Key`): `POST /commands`, `GET /commands/{id}`, `GET /internal/market/candles`, `GET /internal/accounts/{account_ref}/positions`, `GET /internal/accounts/{account_ref}`.

- [x] **Step 1:** Write failing unit tests for `ZoneConverter`, `BrokerCommand` state transitions (`PENDING → LEASED → ACKED_DONE | ACKED_REJECTED | AMBIGUOUS_TIMEOUT | EXPIRED`), `TRADE_RETCODE_*` mapping, `CLOSE_POSITION` requiring `position_ticket`, and `MarketCandle`/`QuoteTick` deduplication.
- [x] **Step 2:** Run `pytest services/mt5-bridge/tests/unit -v` → FAIL.
- [x] **Step 3:** Implement domain, ports, use cases, Mongo adapters (unique indexes on `(user_id, command_id)` and `(user_id, account_ref, symbol, timeframe, time)`), and HTTP routes.
- [x] **Step 4:** Extend `test_ea_contract.py` with failing tests for new EA payloads (`market.json`, `positions.json`, `command_ack.json`), `GET /commands/next`, `IsOrderAlreadyProcessed`, `position=ticket` close, `filling_mode` bitmask, and secret-leak guards; then update `TradingJournalBridge.mq5` and `sample_payloads/` until all pass.
- [x] **Step 5:** Write & run `test_bridge_commands_api.py` (TestClient + Mongo) + Ruff → PASS.
- [x] **Step 6:** Commit `feat(mt5-bridge): command queue, market/position ingest, and EA v2`.

---

### Task 4: `backtester` service — causal `advance()` engine, risk metrics, and async runs

**Files:**
- Create: `services/backtester/` (copied from `services/_template`, package `backtester_service`, port `8007`, DB `backtester_db`), including:
  - `domain/{models.py,simulator.py,metrics.py,reconcile.py,errors.py}`
  - `application/ports/{backtest_repository.py,candle_repository.py,market_data_source.py,strategy_gateway.py,clock.py,ids.py}`
  - `application/use_cases/{run_backtest.py,execute_backtest_job.py,list_runs.py,get_run.py,list_run_trades.py,import_candles_csv.py,list_candle_symbols.py}`
  - `adapters/outbound/{mongo_backtest_repository.py,mongo_candle_repository.py,bridge_candles_source.py,strategies_http_gateway.py,system_clock.py,uuid_ids.py}`
  - `adapters/inbound/http/{router.py,schemas.py,dependencies.py}`, `settings.py`, `bootstrap.py`, `main.py`, `Dockerfile`, `.env.example`, `README.md`
- Modify: `pyproject.toml`, `scripts/dev.ps1`, `AGENTS.md`
- Test: `services/backtester/tests/unit/{test_architecture.py,test_simulator_causality.py,test_risk_metrics.py,test_reconcile.py,test_use_cases.py}`, `services/backtester/tests/integration/test_backtester_api.py`

**Interfaces:**
- Consumes: `strategies` catalog/version contract, `mt5-bridge` `/internal/market/candles` (or user-imported CSV OHLCV).
- Produces:
  - `BacktestRun(id, user_id, strategy_id, strategy_version_id, template_key, params, symbol, timeframe, initial_balance, spread_points, commission_per_lot, slippage_points, status, progress_pct, ambiguous_bars_count, reconciliation_ok, metrics, equity_curve, trades)`
  - `POST /api/v1/backtester/runs`, `GET /api/v1/backtester/runs`, `GET /api/v1/backtester/runs/{run_id}`, `GET /api/v1/backtester/runs/{run_id}/trades`, `POST /api/v1/backtester/candles/import`, `GET /api/v1/backtester/candles/symbols`.

- [x] **Step 1:** Copy `services/_template` to `services/backtester`, register in `pyproject.toml`, `scripts/dev.ps1`, `AGENTS.md`, and install editable into `.venv`.
- [x] **Step 2:** Write failing unit tests: `test_simulator_causality.py` (T-1 signal fills at T open; bullish & bearish SL+TP collisions always fill SL first and increment `ambiguous_bars_count`; spread + commission deducted accurately), `test_risk_metrics.py` (Sharpe, Sortino, Calmar, CAGR, Ulcer Index, VaR/CVaR, max DD), `test_reconcile.py` (`Decimal` reconciliation passes and detects synthetic mismatch), `test_use_cases.py` (lease lock + tenant isolation + CSV OHLCV validation).
- [x] **Step 3:** Run `pytest services/backtester/tests/unit -v` → FAIL.
- [x] **Step 4:** Implement domain (`simulator.py`, `metrics.py`, `reconcile.py`), application use cases, Mongo adapters (`runs`, `candles`), HTTP gateways (`BridgeCandlesSource`, `StrategiesHttpGateway`), and FastAPI router with `BackgroundTasks` execution + synchronous test hook.
- [x] **Step 5:** Write & run `test_backtester_api.py` (TestClient + Mongo) + `test_architecture.py` + Ruff → PASS.
- [x] **Step 6:** Commit `feat(backtester): causal advance() simulator, risk metrics, and async runs API`.

---

### Task 5: `execution` service — paper/live `advance()`, Mandate, `HALT`, ledger, and delta WS quotes

**Files:**
- Create: `services/execution/` (copied from `services/_template`, package `execution_service`, port `8008`, DB `execution_db`), including:
  - `domain/{deployment.py,mandate.py,risk_guard.py,kill_switch.py,ledger.py,reconcile.py,capabilities.py,circuit_breaker.py,errors.py}`
  - `application/ports/{repositories.py,broker_gateway.py,market_data_feed.py,strategy_gateway.py,clock.py,ids.py}`
  - `application/use_cases/{create_deployment.py,start_paper.py,pause_deployment.py,promote_to_live.py,step_deployment.py,reconcile_deployment.py,kill_switch.py,list_deployments.py,get_deployment.py,list_events.py,quote_hub.py}`
  - `adapters/outbound/{mongo_repositories.py,paper_broker_gateway.py,mt5_bridge_broker_gateway.py,bridge_market_feed.py,strategies_http_gateway.py,system_clock.py,uuid_ids.py}`
  - `adapters/inbound/http/{router.py,schemas.py,dependencies.py,ws_quotes.py}`, `settings.py`, `bootstrap.py`, `main.py`, `Dockerfile`, `.env.example`, `README.md`
- Modify: `pyproject.toml`, `scripts/dev.ps1`, `AGENTS.md`
- Test: `services/execution/tests/unit/{test_architecture.py,test_mandate_and_risk_guard.py,test_kill_switch_and_ledger.py,test_reconcile_and_timeouts.py,test_use_cases.py}`, `services/execution/tests/integration/test_execution_api.py`

**Interfaces:**
- Consumes: `strategies` version/eval, `mt5-bridge` (`/commands`, `/internal/accounts/{ref}/positions`, `/internal/market/candles`, `/quotes`).
- Produces:
  - `Mandate` (`@dataclass(frozen=True)`: `user_id`, `deployment_id`, `account_ref`, `expected_trade_mode`, `max_daily_loss_usd`, `max_position_lots`, `max_open_positions`, `allowed_symbols`, `expires_at`, `consent_token_sha256`).
  - `BrokerCapabilities` (`hedging_mode`, `close_by_ticket_required`, `market`, `limit`, `stop`, `bracket`, `oco`, `trailing`).
  - `POST/GET /api/v1/execution/deployments`, `GET /deployments/{id}`, `POST /deployments/{id}/start-paper`, `POST /deployments/{id}/pause`, `POST /deployments/{id}/promote-live`, `POST /deployments/{id}/step`, `POST /deployments/{id}/reconcile`, `GET /deployments/{id}/events`, `GET /capabilities/{broker}`, `GET/POST /kill-switch`, `POST /kill-switch/halt`, `POST /kill-switch/resume`, `WS /api/v1/execution/ws/quotes`.

- [x] **Step 1:** Copy `services/_template` to `services/execution`, register in `pyproject.toml`, `scripts/dev.ps1`, `AGENTS.md`, and install editable into `.venv`.
- [x] **Step 2:** Write failing unit tests: `test_mandate_and_risk_guard.py` (frozen `Mandate`, expired mandate rejected, 3-step lot clamp emitting `ClampEvent`, `reduce_only` close allowed even when daily loss reached, `ClosedMarketOrderMutationError`, `data_quality.is_stale` fail-closed), `test_kill_switch_and_ledger.py` (`HALT` blocks entries & queues `FLATTEN_ALL` / `CLOSE_POSITION(position_ticket)`, SHA-256 `SessionRecord` detects tampering), `test_reconcile_and_timeouts.py` (`BookMismatch` halts deployment, `ReadTimeout`/`AMBIGUOUS_TIMEOUT` sets `reconciling` without retry, `paper`/`demo` gate blocks `real` accounts), `test_use_cases.py` (promotion gate enforces `min_paper_trades` & zero unresolved `BookMismatch`).
- [x] **Step 3:** Run `pytest services/execution/tests/unit -v` → FAIL.
- [x] **Step 4:** Implement domain, ports, use cases (`QuoteHub` delta broadcast + `CircuitBreaker`), Mongo adapters, `PaperBrokerGateway`, `Mt5BridgeBrokerGateway`, HTTP + authenticated WS router.
- [x] **Step 5:** Write & run `test_execution_api.py` (TestClient + WebSocket + Mongo) + `test_architecture.py` + Ruff → PASS.
- [x] **Step 6:** Commit `feat(execution): paper/live advance coordinator, Mandate, KillSwitch, and WS quotes`.

---

### Task 6: Cross-service acceptance suite, deploy wiring, and docs closure

**Files:**
- Modify: `tests/acceptance_services/harness.py`, `deploy/docker-compose.yml`, `deploy/traefik/dynamic.yml`, `docs/services-catalog.md`, `docs/architecture.md`, `docs/CHANGELOG.md`, `specs/README.md`
- Create: `tests/acceptance_services/test_strategy_backtest_live_flow.py`

**Interfaces:**
- Consumes: all 8 in-process apps (`auth`, `journal`, `analytics`, `mt5`, `mt5-bridge`, `strategies`, `backtester`, `execution`).

- [ ] **Step 1:** Write failing `test_strategy_backtest_live_flow.py`: register User A & User B → A registers EA token & heartbeat (`demo`, `hedging`) → EA pushes market candles/ticks → A versions `ema_atr_trend` → runs backtest (`reconciliation_ok=True`) → starts paper deployment & steps until promotion gate passes → confirms immutable `Mandate` (`promote-live`) → live step enqueues command in `mt5-bridge` → EA polls `/commands/next`, acks fill, pushes deal → `journal` records trade → `BookMismatch` & `HALT` flatten verified (`position=ticket`) → User B sees 404/empty on every endpoint.
- [ ] **Step 2:** Wire `strategies`, `backtester`, `execution` into `harness.py` and run `pytest libs/shared/tests services tests -q -rs` → PASS (0 skipped).
- [ ] **Step 3:** Update `deploy/docker-compose.yml`, `deploy/traefik/dynamic.yml`, `docs/services-catalog.md`, `docs/architecture.md`, `docs/CHANGELOG.md`, `specs/README.md`.
- [ ] **Step 4:** Run `ruff check . && ruff format --check .`, `python scripts/update_changelog.py --check-only`, and `pytest libs/shared/tests services tests -q -rs` → PASS.
- [ ] **Step 5:** Commit `test(acceptance): spec 003 end-to-end flow and docs`.

## Rulings

Deviations decided during execution: `Task N: <finding> — <decision> — <cost if wrong>`.
