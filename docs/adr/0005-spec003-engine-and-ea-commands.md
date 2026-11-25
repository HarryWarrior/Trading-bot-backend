# 0005 — Clean-room advance() engine and MT5 EA command channel (Spec 003)

- **Status:** accepted
- **Date:** 2026-11-25
- **Spec:** `specs/003-strategy-backtest-live/`

## Context

Spec `003` needs one strategy code path across backtest, paper, and live execution in a multi-tenant FastAPI + MongoDB SaaS where live MT5 accounts connect through the user's MQL5 Expert Advisor (`TradingJournalBridge.mq5`, ADR 0002) without DLLs or stored broker passwords.

We benchmarked `NautilusTrader 1.231.0` (`LGPL-3.0`) against a clean-room Python `advance()` engine in `../trading-ai-lab/experiments/spec003_engine_eval/` (10,000 M15 EURUSD bars, Python 3.12):
- `NautilusTrader` + `QuantStats` expanded `site-packages` to `779.8 MB` (111 `.pyd` binaries), added `144.7 MB` RSS on import (`13.0 s` cold / `1.39 s` warm), held `208.4 MB` across 10 sequential runs, defaulted to optimistic `TP`-before-`SL` intra-bar bar fills (`bar_adaptive_high_low_ordering=False`, and still hit `TP` on `High`-closer-to-`Open` bars even with `adaptive=True`), and uses a stateful single-node `TradingNode` actor loop mismatched with multi-tenant horizontal FastAPI services polling an EA over HTTP.
- The clean-room Python `advance()` engine imported in `0.044 s`, held `32.0 MB` RSS flat across 10 runs, ran 10k M15 bars in `178.8 ms` with precomputed causal views (`896 ms` for 50k bars), resolved every intra-bar SL/TP collision pessimistically (`SL` first) with `intra_bar_ambiguous` tracking, and modeled MT5 `Decimal` lots + `position=ticket` hedging closes + stateless MongoDB command queues naturally.
- `QuantStats 0.0.86` added `4.78 s` import latency and dragged `yfinance`, `curl_cffi`, `matplotlib`, and `seaborn` into stateless API services that already delegate charting to Nuxt 3 (`Plotly.js` / `Lightweight Charts`).

## Decision

1. **Backtest & execution engine:** Implement a clean-room hexagonal Python `advance()` engine (`CausalMarketView[:i+1]`, `OrderIntent`, `Mandate`, `KillSwitch`, `ClampEvent`, `SessionRecord` SHA-256 chain, `BookMismatch`) behind `BacktestEngine` and `BrokerGateway` ports across `strategies`, `backtester`, and `execution`. Keep `NautilusTrader` and `ib_async` as future optional adapters behind those ports.
2. **Risk metrics:** Implement Sharpe, Sortino, Calmar, CAGR, Ulcer Index, and VaR/CVaR in pure Python/`numpy`/`Decimal` inside `backtester` (cross-validated against `QuantStats` in `trading-ai-lab`) instead of adding `quantstats` as a runtime dependency.
3. **MT5 EA command channel:** Use adaptive `WebRequest` HTTP short-polling (`1–2 s` when armed live, `60 s` idle) over `mt5-bridge` (`GET /commands/next`, `POST /commands/{id}/ack`, `POST /ingest/market`, `POST /ingest/positions`), with `command_id` + `(magic, TB:<short_id>)` idempotency, `position=ticket` hedging closes, `trade_mode`/`margin_mode` heartbeat binding, and fail-closed `RECONCILING`/`HALT` on ambiguous timeouts (`ReadTimeout`, `TRADE_RETCODE_TIMEOUT`, `TRADE_RETCODE_CONNECTION`) without blind automatic retries.

## Consequences

- Zero LGPL/Cython/Rust or plotting/scraping bloat in production microservices (`~32 MB` worker footprint vs `~208 MB`).
- Guaranteed parity between backtest, paper, and live (`Strategy.on_bar`) plus pessimistic intra-bar transparency.
- Sub-second HFT/L2 tick simulation and IBKR equities/options remain future adapters behind existing ports.
- `TradingJournalBridge.mq5` remains DLL-free on native `WebRequest` and must be compiled in MetaEditor before live demo testing.
