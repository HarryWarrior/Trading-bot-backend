# Changelog - Trading Bot Backend API

## [Unreleased]

### Added (Spec 020)
- `services/backtester`:
  - Expanded `SymbolSpec.classify_asset_class` and `SymbolSpec.for_symbol` with accurate multi-asset defaults (`forex`, `forex_jpy`, `metals`, `indices`, `energy`, `crypto`) and added `BacktestBatch`, `BatchSymbolItem`, `BacktestBatchAggregate`, `NormalizedEquitySeries`, `BatchStatus`, `AssetClass`, `BacktestBatchNotFound`, and additive `BacktestRun.batch_id`.
  - Added pure Decimal cross-market aggregation (`domain/batch_metrics.py`: `evaluate_symbol_pass`, `normalize_equity_curve`, `compute_composite_curve`, `compute_batch_aggregate`).
  - Added `BacktestBatchRepository` (`InMemoryBacktestBatchRepository` & `MongoBacktestBatchRepository` on `backtest_batches`), bounded `asyncio.Semaphore` orchestration (`CreateBacktestBatch`, `ExecuteBacktestBatch`, `ListBacktestBatches`, `GetBacktestBatch`, `SetBatchFavorite`, `batch_max_concurrency=2`), and `/api/v1/backtester/batches*` endpoints (`POST /batches`, `GET /batches`, `GET /batches/{batch_id}`, `PATCH /batches/{batch_id}/favorite`) with unit & HTTP contract tests (`test_batch_metrics.py`, `test_batch_use_cases.py`, `test_batches_http.py`).

### Added (Strategies & Deploy)
- `services/strategies`:
  - Added strategy favorites toggle (`is_favorite`) and approval lock (`is_locked`, returning `409` on modifications) with unit tests (`tests/unit/test_strategy_favorites_and_lock.py`).
- `deploy`:
  - Fixed Traefik upstream ports (`backtester:8007`, `execution:8008`) and `mt5-bridge` routing priority in `deploy/traefik/dynamic.yml`, parameterized `CORS_ORIGINS`, and added missing `BACKTESTER_URL`/`JOURNAL_URL`/`AUDIT_*` wiring in `deploy/docker-compose.yml`.
  - Added single-port production stack (`deploy/docker-compose.prod.yml`, `deploy/traefik/dynamic-prod.yml`, `deploy/.env.prod.example`, root `.dockerignore`) bundling MongoDB 7, Traefik (with `api.trading.local` network alias for MT5 `WebRequest`), the static Nuxt Nginx frontend, all 8 backend microservices, and containerized MetaTrader 5 under Wine/KasmVNC (`gmag11/metatrader5_vnc:2.4`).

### Added (Spec 018)
- `services/journal`:
  - Added `TradeRepository.get_by_position`, `GetTradeByPosition`, and service-key guarded `GET /api/v1/journal/internal/trades/by-position?user_id=&account_ref=&position_id=` (`source="mt5"`, `404` on missing or cross-tenant) for exact real-money PnL/R settlement.
- `services/execution`:
  - Added pure canonical bilingual legal risk disclosure (`domain/disclaimer.py`: `LIVE_RISK_DISCLAIMER_VERSION = "2026-12-v1"`, deterministic `sha256`, 4 required clauses, immutable `DisclaimerAcceptance` persisted in MongoDB `disclaimer_acceptances`), 8-check `evaluate_live_preflight` (fail-closed `demo_gate_and_parity_passed` requiring `baseline is not None`, `sufficient_sample` vs `dep.min_paper_trades`, `orders_queued > 0`, `status != "high_drift"`, rejecting `allow_min_lot_floor_override=True` on `real`), `unpriced_closures_count` on `ParityDriftReport`, and new error codes (`400 RISK_DISCLAIMER_REQUIRED`, `409 DISCLAIMER_VERSION_MISMATCH`, `409 LIVE_PREFLIGHT_FAILED`, `409 MANUAL_RESUME_REQUIRED`).
  - Generalized `demo_step.py` into `step_managed_broker` shared by `BROKER_DEMO` and `LIVE` with non-USD `tick_value` fail-closed (`SKIPPED_INVALID` on `real`), `ACKED_DONE`-only `MODIFY_SL_TP` SL/BE commits, account-level combined exposure & daily loss guards (`d.mode == dep.mode`, counting in-flight `OPEN_MARKET` `pending_commands`), active `Mandate` sizing & `evaluate_order_guard`, UTC `date()` daily resets, and `magic`-scoped `HALT`.
  - Added `JournalGateway`/`JournalHttpGateway` and idempotent `pending_settlements` snapshot retention & ticket dedupe in `ReconcileDeployment` (`r_multiple` strictly from entry `initial_sl` snapshot, UTC `close_time` attribution, `consecutive_losses` reset only on `net_pnl_usd > 0`).
  - Enforced strict `no-auto-resume` on `LIVE` (`auto_pause_on_breach=True` unconditionally, `requires_manual_resume=True`, account disarm + sibling `LIVE` pause/audit on any breach, mode violation, `BookMismatch`, `BrokerAmbiguousTimeout`, or runner exception) with `Spec 009` audit events (`execution.live_disclaimer_accepted`, `execution.live_circuit_breaker_paused`, `execution.live_mode_violation`, `execution.live_resumed`).
  - Added `GET /api/v1/execution/live-disclaimer`, `GET /api/v1/execution/deployments/{id}/live-preflight`, `POST /api/v1/execution/deployments/{id}/resume-live`, upgraded `POST /api/v1/execution/deployments/{id}/promote-live` for cross-account Demo→Real promotion (preserving `source_demo_account_ref`, asserting `source != target` and `magic_number` uniqueness, clearing demo state, forcing `allow_min_lot_floor_override=False`, backward-compatible with Spec 003 `expected_trade_mode="demo"`), and added additive `DeploymentOut` / `ParityDriftOut` fields.

### Added (Spec 016)
- `libs/shared`:
  - Added `account_kind: str = "standard"` to `CurrentUser` and `decode_access_token` (`trading_shared.auth`) for `Spec 015` discovery sandbox enforcement.
- `services/backtester`:
  - Added service-key protected `GET /api/v1/backtester/internal/runs/{run_id}?user_id=...` returning full `BacktestRunDetailOut` (`404` on missing or cross-tenant).
- `services/execution`:
  - Added pure `Decimal` domain parity engine: `sizing.py` (`resolve_sl_tp_distances`, `compute_order_volume` across `fixed_lots`/`risk_pct_equity`/`risk_usd_fixed` with live `tick_size`/`tick_value` and `SKIPPED_RISK_TOO_SMALL` vs `allow_min_lot_floor_override`, `evaluate_execution_guards`), `position_manager.py` (monotonic BE + ATR/R-multiple trailing respecting MT5 `stops_level`/`freeze_level`), `preflight.py` (7-check `PreflightReport` + `HigherTimeframeEMA` HTF extraction + `warmup_bars` fallback), `parity.py` (`ParityDriftReport`), and timeframe/FX-weekend awareness in `circuit_breaker.py`.
  - Added `DeploymentMode.SIM_PAPER` / `BROKER_DEMO`, `DeploymentStatus.DEMO_RUNNING`, `DemoMandate`, deterministic per-deployment `magic_number` (`200000..999999`), `canonical_symbol` → `broker_symbol` aliasing, D1 `sim_paper_trades_count` vs `broker_demo` `paper_trades_count` accounting, D3 `strict_magic` hedging reconciliation, and `403 SANDBOX_EXECUTION_FORBIDDEN` enforcement for `discovery_sandbox` JWTs.
  - Added `POST /deployments/from-backtest/{run_id}` (with `409 VERSION_SAVE_REQUIRED` drift guard), `GET /deployments/{id}/preflight`, `POST /deployments/{id}/preflight/sync-candles`, `POST /deployments/{id}/start-broker-demo` (`409 ACCOUNT_MODE_MISMATCH` on non-demo + `Spec 009` `execution.demo_*` audit events), `POST /deployments/{id}/flatten`, `GET /deployments/{id}/parity`, `MongoLeaseRepository`, and autonomous `ExecutionRunnerLoop`.
- `services/mt5-bridge` & `TradingJournalBridge.mq5` v2.1:
  - Added `order_execution_enabled`/`allow_real_execution` heartbeat telemetry, `tick_size`/`tick_value`/`stops_level`/`freeze_level`/`market_open` quote telemetry, `GET /api/v1/mt5-bridge/accounts/{account_ref}/symbols`, optional `magic` filtering on positions, and EA v2.1 (`AllowDemoExecution=true`, `AllowRealAccountExecution=false`, `StreamTimeframes`, `magic`-scoped `FLATTEN_ALL`).

### Added (Spec 014)
- `services/strategies`:
  - Added typed `eval()`-free Declarative Causal Rule AST (`domain/dsl.py`), `StrategyAstValidator` (closed allowlists, AST depth `<= 6`, nodes `<= 64`, indicators `<= 12`, lookback `0..50`, finite `Decimal` constants, `HigherTimeframeEMA.htf > base_timeframe`, `SessionRangeBox` validation, recursive `warmup_bars`, canonical `definition_sha256`, and deterministic `rule_summary_en` / `rule_summary_es`).
  - Added 14 pure-Python zero-lookahead causal indicators (`domain/indicators.py`: `EMA`, `SMA`, `RSI`, `ATR`, `ADX`, `BollingerBands`, `DonchianChannel`, `MACD`, `SessionRangeBox`, `HigherTimeframeEMA`, plus Spec 014 v2 `SwingPivotStructure`, `FairValueGap`, `SessionVWAP`, `AtrPercentileRegime`), `CausalDslEvaluator` (`domain/dsl_evaluator.py`) with `exit`-before-`entry` same-bar precedence and `conflict_policy == "skip"`, and 7 Starter Blueprints (`domain/blueprints.py`, adding `smc_bos_fvg_pullback` and `vwap_adx_exhaustion_reversion`).
  - Extended `UserStrategy` and `StrategyVersion` backward-compatibly (`kind`, `blueprint_key`, `definition`, `definition_sha256`, `warmup_bars`, `last_rigor_run_id`), added `GET /api/v1/strategies/builder/catalog`, `POST /api/v1/strategies/builder/validate`, `POST /api/v1/strategies/{id}/versions/{vid}/promotion-readiness`, `GET /api/v1/strategies/{id}/versions/{vid}/export`, `GET /api/v1/strategies/internal/promotion-readiness`, `HttpBacktesterGateway`, and `AuditRecorder` emission (`create_strategy`, `create_version`, `promotion_readiness`, `strategy_exported`).
- `services/backtester`:
  - Extended `CausalSignal` (`exit_long`, `exit_short`) and `BacktestRun` (`strategy_kind`, `definition_sha256`), updated `run_causal_simulation` for bar-`t`-open `SIGNAL` exits and zero-ATR `skipped_risk_too_small_count` guards, hydrated `risk_config`/`execution_guards` from resolved strategy versions, and added `GET /api/v1/backtester/internal/runs/rigor`.
- `services/execution`:
  - Added `strategy_kind` and `definition_sha256` on `Deployment`, `PromotionGateBlocked` (`409 PROMOTION_GATE_BLOCKED`), and mandatory fail-closed Spec `010` rigor verification on `StartPaper` and `PromoteToLive` for `custom_dsl` deployments alongside Spec `003` `Mandate` + `HALT`.

### Added (Spec 010)
- `services/strategies`:
  - Added `market_regime` and `recommended_risk_config` metadata to `StrategyTemplate` / `TemplateOut` across `ema_atr_trend` (`trend`, `2.0R`), `rsi_mean_reversion` (`range`, `1.5R`), and new causal session-breakout preset `london_ny_breakout_rr` (`session_breakout`, `2.5R`).
  - Persisted optional `risk_config` and `execution_guards` on `StrategyVersion` (`POST /strategies`, `POST /strategies/{id}/versions`, `/internal/resolve`) and added strict `params_override` validation and evaluation on `POST /api/v1/strategies/internal/signals`.
- `services/backtester`:
  - Extended `SymbolSpec` (`pip_size`, `tick_size`, `lot_step`, `min_lot`, `max_lot`, rollover schedule & `3x` Wednesday swaps) and added `RiskConfig` (`atr_multiple`/`pips` SL, `rr_multiple`/`atr_multiple`/`pips` TP, `fixed_lots`/`risk_pct_equity`/`risk_usd_fixed` sizing floored to `lot_step` with `skipped_risk_too_small_count`, post-bar break-even & monotonic trailing stops), `ExecutionGuards` (UTC wrap-around session window, `max_spread_pips`, `max_spread_to_sl_ratio` up to `0.25` with `> 0.15` warning), and `ValidationConfig`.
  - Added `OhlcvIntegrityValidator` (`DataIntegrityReport`, strict UTC monotonicity, duplicate/OHLC checks, `fx_24_5` vs `crypto_24_7` gap detection, strictly causal `ffill` only) and extended `reconcile_backtest_accounting()` for `gross_pnl + swap_usd - commission`.
  - Added `payoff_ratio` (`avg_win / avg_loss`) and R-multiple metrics (`avg_r`, `expectancy_r`, `sqn`, `total_swap_usd`, `exposure_pct`, `turnover_per_30d`), deterministic `select_representative_picks()`, pure-Python `SplitMix64` PRNG, `BenchmarkSuite` (Buy-and-Hold + `N=200` Random Monte Carlo P5–P95 bands), `CostSensitivityReport` (`0x..3x` multipliers with base-spread guard preservation and `breakeven_friction_multiplier`), and `PeriodStabilityReport` (`is_oos_split`, `train_val_test`, `walk_forward` with `embargo_bars`, Deflated Sharpe Ratio, and optional Block Bootstrap CI).
  - Separated trade and benchmark storage into indexed MongoDB collections `backtest_trades` and `backtest_benchmarks`, added DB-level `skip`/`limit` pagination on `GET /api/v1/backtester/runs/{run_id}/trades`, `is_favorite` + `start_date` / `end_date` summary fields with `PATCH /api/v1/backtester/runs/{run_id}/favorite` and `GET /runs?favorites_only=true`, `params_override` forwarding on `POST /runs`, and `GET /api/v1/backtester/runs/{run_id}/benchmarks`, `GET /api/v1/backtester/runs/{run_id}/cost-sensitivity`, and bounded lazy `GET /api/v1/backtester/runs/{run_id}/trades/{trade_number}/context` (`<= 200` bars with two-anchor truncation).

### Added (Spec 009)
- **ADR 0006 (`docs/adr/0006-observability-and-audit-service.md`):** adopted Level 1 structured JSON `stdout` logging, recursive secret redaction, end-to-end `X-Request-ID` correlation, and a standalone append-only `audit` microservice (`audit_db`, port `8010`), with Level 2 hooks reserved for OpenTelemetry/Sentry/Loki.
- `libs/shared` (`trading_shared`): `context.py` (`ContextVar` correlation), `redaction.py` (recursive dict/list key redaction and `Bearer`/MongoDB URI/`X-Service-Key` string scrubbing), `logging.py` (`JsonFormatter` on `stdout` + `uvicorn` integration), `request_id.py` (`^[A-Za-z0-9._-]{1,64}$` validation, context binding/reset, structured `trading_shared.access` log), `auth.py` (`user_id_var` binding), `errors.py` (`ErrorResponse.request_id` + `render_error`), `http_client.py` (`outbound_trace_headers` + `create_async_client`), and `audit.py` (`AuditEventDraft`, `AuditRecorder`, `NoOpAuditRecorder`, resilient `HttpAuditRecorder` with `1.5s` timeout and structured JSON `ERROR` fallback).
- `services/audit` (port `8010`, `audit_db.audit_events`): append-only audit trail with `POST /api/v1/audit/events` (`X-Service-Key` fail-closed), `GET /api/v1/audit/events` (JWT-scoped), `GET /api/v1/audit/events/{event_id}` (`404` on missing or cross-tenant), `GET /api/v1/audit/admin/events` (`admin` role), MongoDB indexes + `AUDIT_RETENTION_DAYS` (default `365`) TTL, and zero `PUT`/`PATCH`/`DELETE` routes.
- Wired `service_name` JSON logging, `render_error` (`request_id`), outbound `X-Request-ID` propagation, `ingest_token_owner` `user_id` binding, and `AuditRecorder` emission (`auth.*`, `mt5_bridge.*`, `execution.*` with non-blocking `execution.halt`) across all 8 existing services, plus cross-service acceptance tests in `tests/acceptance_services/test_observability_and_audit.py`.

### Removed
- **BREAKING:** legacy monolith `app/` (port 8000, `trading_bot_db`), its tests (`tests/test_analytics.py`, `tests/test_mt5.py`, `tests/acceptance/`) and the root `requirements.txt`. Install per package: `pip install -e libs/shared -e "services/<name>[dev]"`. The cross-service `tests/acceptance_services/` suite covers every legacy behavior and known bug.
- `scripts/update_changelog.py` no longer reads `app/main.py`: the root `VERSION` file (3.0.0, the version being prepared) is the single source. `--check-only` passes when the CHANGELOG has a `[VERSION]` section or a non-empty `[Unreleased]`; `--bump` releases `[Unreleased]` and writes `VERSION`.
- Services catalog: auth, journal, analytics and mt5 are `active`.

### Changed (plan 3 final review)
- mt5: never launches the terminal (process probe via `psutil`, `initialize(path=...)` only for exactly one running terminal; new `MULTIPLE_TERMINALS` 409); new `MT5_SERVER_TIMEZONE` (IANA zone with optional shift such as `America/New_York+7`, needs `tzdata` on Windows) converts deals and candles per timestamp (DST and weekend safe, `SERVER_TIMEZONE_MISMATCH` 409 when it contradicts the live tick); history end bound is local now + 2 days; positions with entry deals of both sides are skipped (`mixed entry sides`).

### Changed (plan 2 final review)
- analytics: withdrawals/adjustments shift the equity peak (only trades create drawdown); starting balance, ending balance and drawdown % are `null` unless every traded account in scope has balance data, and drawdown % is `null` if equity ever goes below 0.
- journal: MT5 correction/charge/bonus/commission-type deals become signed `adjustment` balance events; unknown deal types are reported in `skipped_rows`; the account-summary block after Deals is ignored; skipped rows report absolute file/sheet row numbers; flat-file uploads share the stable account ref `upload` (overlapping re-imports never duplicate).
- root `requirements.txt` (legacy app): `python-multipart` 0.0.6 → 0.0.20.

### Changed (spec 002 final review)
- mt5-bridge: `/ingest/deals` answers also carry `balance_events` and `skipped` positions (logged at WARNING); a journal-rejected batch logs its ticket range and count.

### Added (Specs & Research)
- `docs/integrations/README.md`: evaluated 24+ AI/ML, backtesting, MCP, and fundamental/portfolio GitHub repositories (with SaaS license verdicts) and documented the sibling `trading-ai-lab` quarantine workspace.
- `specs/`: verified `002` & `003` as `done`; enriched draft `004`; drafted `005`–`013` and locked recommended design decisions in `009`–`012`; updated planned services (`journal-ai` port `8009`, `audit` port `8010`, `ml-lab`, `market-intel`, `research-agents`) in `docs/services-catalog.md`.
- `specs/011-contextual-help-and-tutorials/`: approved boundary spec & plan locking Decision 1 (zero backend service/endpoint/DB changes in v1; tour state persisted in frontend `localStorage`; optional `auth` preferences sync deferred to v1.1).

### Added (Spec 003)
- **ADR 0005 (`docs/adr/0005-spec003-engine-and-ea-commands.md`):** adopted the clean-room Python `advance()` causal simulator + pure Python/NumPy risk metrics + adaptive EA command queue (`2 s` armed / `60 s` idle) based on quantitative benchmark in `trading-ai-lab/experiments/spec003_engine_eval/`.
- `services/strategies` (port 8006, `strategies_db`): curated causal strategy templates (`ema_atr_trend`, `rsi_mean_reversion`), `CausalMarketView[:i+1]` causal slicing, versioned user strategies, trailing-slash collection route aliases (`POST /`, `GET /`) preventing cross-origin `307 -> 401` redirects via dev proxy, and service-key protected `/internal/{resolve,evaluate,signals}` endpoints.
- `services/mt5-bridge` & `TradingJournalBridge.mq5` v2: DST-aware `ZoneConverter`, `trade_mode`/`margin_mode`/`broker_timezone` heartbeat metadata, `live_armed` adaptive polling (`2 s` vs `60 s` with `5 s` idle command poll), `BackfillBars = 2000` market candle backfill, read-only `FETCH_CANDLES` command execution (safe even with `EnableOrderExecution = false`), URL-encoded broker server query param, `POST /ingest/{market,positions}`, `GET /commands/next`, `POST /commands/{id}/ack`, internal `/internal/market/symbols`, `/internal/accounts`, `/internal/commands/{command_id}` routes (`50000` candle query limit), idempotent `(user_id, command_id)` command queue with `TRADE_RETCODE_*` classification, and hedging `position=ticket` closes.
- `services/backtester` (port 8007, `backtester_db`): causal T-1 → T open bar simulator, pessimistic SL-before-TP collision resolver (`ambiguous_bars_count`), Sharpe/Sortino/Calmar/CAGR/Ulcer/VaR/CVaR risk metrics, `Decimal` accounting reconciliation, distributed run lease, CSV/bridge OHLCV storage, on-demand `POST /candles/sync` and `GET /candles/sync/{command_id}`, merged `GET /candles/symbols` (local + MT5 bridge), and automatic historical candle refresh/backfill before running backtests.
- `services/execution` (port 8008, `execution_db`): Paper → Promotion Gate (`min_paper_trades`) → Live workflow, frozen `Mandate` consent hashing, 3-step quantity clamping (`ClampEvent`), fail-closed `DataQuality`/`CircuitBreaker`, SHA-256 hash-chained `SessionRecord` ledger, hedging `BookMismatch` reconciliation, global `HALT` kill switch, and authenticated `WS /api/v1/execution/ws/quotes` delta stream.
- Cross-service acceptance suite `tests/acceptance_services/test_strategy_backtest_live_flow.py` running all 8 services end-to-end against real MongoDB.

### Added
- `services/mt5-bridge` (port 8005, `bridge_db`): ingest tokens (plaintext shown once, hashed, revocable), broker accounts with heartbeat status (`connected` within 5 minutes), `POST /ingest/deals` and `/ingest/heartbeat` for the MT5 EA, deals forwarded to journal. Lists are paginated `{items, pagination}`. The EA source (`services/mt5-bridge/ea/TradingJournalBridge.mq5`, native `WebRequest`, no DLL) is written *(awaiting compile and real-account verification, Task 8)*.
- mt5-bridge EA: heartbeat before backfill, `HistorySelect` backfill and `OnTradeTransaction` deals in batches of at most 200 through a file queue (`MQL5\Files\TradingJournalBridge\`), retry with exponential backoff capped at 5 minutes on 503/network errors, batch dropped on other 4xx, stop on 401; never logs the token. Queue writes are checked (no high-water-mark advance on failure, no partial queue replacement) and torn queue lines are skipped. Contract test `tests/unit/test_ea_contract.py` and sample payloads in `ea/sample_payloads/`. `*.ex5` is git-ignored.
- journal: `POST /api/v1/journal/ingest/deals` (service key): raw MT5 deals paired by `position_id` into trades, idempotent per deal.
- Cross-service acceptance test `tests/acceptance_services/test_ea_bridge_flow.py` (token, push, dedupe, revoke, heartbeat, tenant isolation).
- `AGENTS.md`, `.agents/rules/` and `.agents/templates/`: single source of rules for AI agents (replaces `.gemini/rules`).
- `libs/shared` (`trading_shared`): response envelope, pagination (`page_params`), error envelope, settings, logging.
- `services/_template`: canonical hexagonal microservice with architecture test.
- `docs/`: architecture, services catalog, ADRs 0001-0003, integrations research log.
- `specs/`: spec workflow and drafts 001-004 (service migration, MT5 EA bridge, backtest-to-live, AI journal).

- `tests/acceptance/`: end-to-end acceptance suite of the legacy API (28 passing behaviors, 14 known bugs as strict xfail).

- `libs/shared`: `trading_shared.auth` (local JWT verification, `require_role`), `trading_shared.mongo` (Motor client, idempotent indexes) and `trading_shared.request_id` (`X-Request-ID` middleware).
- `services/auth` (port 8001, `auth_db`): sign-up with email code, sign-in, rotating refresh tokens, sign-out, password reset, roles; codes are only logged locally when no SMTP is set.
- `services/auth/scripts/migrate_legacy_users.py` and `promote_admin.py`.
- `scripts/dev.ps1`: dev runner for the new services (auth, journal, analytics); refuses to start if their `JWT_SECRET_KEY` values differ.
- `services/journal` (port 8002, `journal_db`): MT5 HTML/XLSX and flat CSV/XLSX report parsers, idempotent per-user trade and balance-event import, trades/accounts/dataset queries, MT5 ingest endpoint. Uses `python-multipart` 0.0.20.
- `services/analytics` (port 8003, stateless): KPI summary, equity/drawdown, daily, monthly, by-symbol and hourly stats computed from the journal API (503 `JOURNAL_UNAVAILABLE` when journal is down).
- Root pytest config: `asyncio_mode = "auto"`, `--import-mode=importlib`, default `-m 'not private'`; `-m private` reads real reports from git-ignored `data/private/`.
- `services/mt5` (port 8004, `mt5_db`): attaches to the open, logged-in MetaTrader 5 terminal on the Windows host (ADR 0004); admin-only link, status, sync and unlink of the terminal account, closed-trade sync into journal, and candles (`/rates`). No broker credentials are stored.
- journal: service-to-service ingest authenticated with `INGEST_SERVICE_KEY` (shared with mt5; at least 32 characters).
- `MetaTrader5` Python package dependency (Windows only) for `services/mt5`.
- pytest marker `live` (needs a running, logged-in MT5 terminal; run with `-m live`, deselected by default).
- `scripts/dev.ps1`: starts mt5 (8004) and refuses to start if `INGEST_SERVICE_KEY` of journal and mt5 is missing or differs.
- ADR 0004: MT5 terminal adapter.

### Changed
- Sample data moved to `data/samples/`; real reports go in git-ignored `data/private/`.
- `scripts/inspect_excel.py` takes the report path as an argument.

### Removed
- `docs/project-spec.md`, `docs/tech-spec.md` (folded into `docs/architecture.md` and `.agents/rules/`).

---

## [2.0.4] - 2026-09-08

### ✨ Added
- MetaTrader 5 multi-account management with live telemetry handshake and account switcher

---

## [2.0.2] - 2026-09-08

### ✨ Added
- MetaTrader 5 live integration and conflict resolution for pymongo/bson

---

## [2.0.0] - 2025-12-03 - Sistema de Autenticación Completo 🔐

### ✨ Nuevas características principales

#### Sistema de Autenticación (Auth Service Microservice)
- **Registro de usuarios (Sign-up)**
  - Validación de email único
  - Hash seguro de contraseñas con bcrypt
  - Generación automática de código de verificación
  - Envío de email de verificación con template HTML profesional

- **Autenticación (Sign-in/Sign-out)**
  - Login con email y password
  - Generación de JWT tokens (HS256)
  - Sesiones persistentes en MongoDB
  - Invalidación de sesiones (logout)
  - Validación de email verificado antes de login

- **Verificación de Email**
  - Código de 6 dígitos con expiración de 15 minutos
  - Endpoint para reenviar código
  - Email de bienvenida después de verificar
  - Templates HTML profesionales con gradientes

- **Recuperación de Contraseña**
  - Solicitud de reset con envío de email
  - Token JWT con expiración de 1 hora
  - Flow completo de password reset
  - Invalidación de todas las sesiones al resetear

- **Gestión de Sesiones**
  - Almacenamiento en MongoDB con índices optimizados
  - Validación automática en cada request
  - Limpieza de sesiones expiradas (endpoint admin)
  - Token incluye user_id, email, y role

- **Roles de Usuario**
  - `user`: Usuario normal
  - `trader`: Trader con permisos especiales
  - `admin`: Administrador del sistema

- **OAuth (Estructura preparada)**
  - Endpoints definidos para Google y GitHub
  - Schema para cuentas OAuth
  - Base de datos lista (colección `accounts`)

### 🗄️ Base de Datos MongoDB

#### Colecciones
- **users**: email (unique), password_hash, name, role, email_verified, created_at
- **sessions**: user_id, token (unique), expires_at, created_at
- **verifications**: identifier, code, expires_at, created_at
- **accounts**: user_id, [provider, provider_id] (compound unique), created_at

---

## [1.1.0] - 2025-11-25 - Soporte para archivos Excel

### ✨ Nuevas características
- **Soporte para archivos XLSX/XLS**: Ahora el sistema acepta archivos de Excel además de CSV
  - Formatos soportados: `.csv`, `.xlsx`, `.xls`
  - Validación automática de extensiones en el endpoint de upload
  - Detección automática del formato de archivo para procesamiento
- **TradeParserService**: Detección dinámica de cabeceras y soporte bilingüe.
