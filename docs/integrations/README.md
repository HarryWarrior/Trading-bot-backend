# Integrations research log

Before building a tool from scratch, look for a proven open-source project or API. Record every
evaluation here (accepted or rejected) so nobody repeats it.

**Criteria:** license compatible with SaaS use · maintained (recent releases, issues answered) ·
fits our stack (Python service or language-agnostic API) · works multi-user · cost · security.

Deep source-code teardowns of the reference repositories live in the sibling experimentation workspace
`../trading-ai-lab/docs/repos/` (never imported into production code when license-restricted).

## Evaluated

| Name | URL | License | Purpose | Verdict | Spec | Date |
|---|---|---|---|---|---|---|
| dingmaotu/mql-zmq | https://github.com/dingmaotu/mql-zmq | Apache-2.0 | ZeroMQ binding for MQL5 (transport) | Not adopted: needs libzmq DLLs and "Allow DLL imports", a broker/prop-firm blocker, plus a listener on our side; WebRequest is simpler. Last push 2023-12-19; no JSON, no queue | 002 | 2026-11-24 |
| dennislwm/MQL5-JSON-API (fork of luciotato/MQL5-JSON-API) | https://github.com/dennislwm/MQL5-JSON-API | GPL-3.0 | ZeroMQ + `Json.mqh` EA to drive MT5 from Python | Not adopted: GPL-3.0 is incompatible with distributing our EA; ZeroMQ/DLL; fork last push 2020-10-22 (upstream 2019-05-26) | 002 | 2026-11-24 |
| vdemydiuk/mtapi | https://github.com/vdemydiuk/mtapi | MIT | .NET/WebSocket bridge MT4/MT5 for C# clients | Not adopted: needs DLL + Windows .NET host per terminal; wrong direction (client drives MT5). Active (last push 2026-11-24) | 002 | 2026-11-24 |
| DevRico003/mt5-rest-api | https://github.com/DevRico003/mt5-rest-api | None declared (all rights reserved) | REST server via C++ DLL | Not adopted: no license, DLL, runs server-side per terminal. Last push 2025-12-03 | 002 | 2026-11-24 |
| mikha-dev/mt5-rest, cyrus13/rest-mql | https://www.github.com/mikha-dev/mt5-rest, https://github.com/cyrus13/rest-mql | unknown (not checked) | REST wrappers (DLL/C# based) | Not adopted: DLL-based; rest-mql per its description does no JSON handling | 002 | 2026-11-24 |
| MQL5 JSON Library (ding9736), CodeBase 62735 | https://www.mql5.com/en/code/62735 | unknown: no license stated (MQL5 site terms only) | JSON parse/build in MQL5 | Not adopted for copying: license unclear. Reference only. Published 2025-08-17, updated 2026-09-15 | 002 | 2026-11-24 |
| Connexus (joaopedrodev), MQL5 article 15795 | https://www.mql5.com/en/articles/15795 | unknown; "all rights reserved by MetaQuotes" | WebRequest wrapper library (article series) | Not adopted: no license, no retry/queue, JSON built by hand. 2024-09-20 | 002 | 2026-11-24 |
| MetaApi (metaapi.cloud) | https://metaapi.cloud/ ; SDK https://github.com/metaapi/metaapi-python-sdk | SDK license: NOASSERTION per GitHub (unknown); service is paid (docs: free tier for testing/personal use; homepage listed $30/month, pricing marked unavailable) | Cloud MT5 access, needs investor/broker password | Not adopted now: stores broker credentials (violates ADR 0002) and costs per account. Kept as a future fallback adapter behind the same port. SDK last push 2026-05-12 | 002 | 2026-11-24 |
| nautechsystems/nautilus_trader (`1.231.0`) | https://github.com/nautechsystems/nautilus_trader | LGPL-3.0 | Event-driven Rust+Python backtest and live engine | **Not adopted for 003 v1** after `trading-ai-lab` benchmark: 779.8 MB `site-packages` (with `quantstats`), 13.0 s cold / 1.39 s warm import, 208.4 MB RSS, optimistic default bar SL/TP fills (`bar_adaptive_high_low_ordering=False`), stateful `TradingNode` per-account loop mismatched with horizontal async EA polling. Kept as future optional `BacktestEngine` adapter | 003 | 2026-11-25 |
| QuantConnect/Lean | https://github.com/QuantConnect/Lean | Apache-2.0 | Multi-asset C# + Python engine | Not adopted for v1: >10 GB .NET+Python worker images and container orchestration overhead | 003 | 2026-11-25 |
| ranaroussi/quantstats (`0.0.86`) | https://github.com/ranaroussi/quantstats | Apache-2.0 | Risk metrics & tearsheets | Not adopted as runtime dependency: 4.78 s import dragging `yfinance`/`matplotlib`/`seaborn`/`scipy`. Implement pure Python/`numpy`/`Decimal` risk metrics in `backtester` and cross-check formulas in `trading-ai-lab` | 003 | 2026-11-25 |
| ib-api-reloaded/ib_async | https://github.com/ib-api-reloaded/ib_async | BSD-2-Clause | Async Python IBKR API | Future IBKR adapter candidate behind `BrokerGateway` port (after MT5 v1) | 003 | 2026-11-25 |
| kernc/backtesting.py · mementum/backtrader · polakowo/vectorbt · Lumiwealth/lumibot | GitHub OSS backtesters | AGPL-3.0 / GPL-3.0 / Apache-2.0 + Commons Clause / GPL-3.0 | Python backtesting/live frameworks | **Rejected for SaaS** (incompatible copyleft or commercial SaaS ban). Clean-room pattern references only (`[:i+1]` causal slicing, pessimistic SL/TP, `BrokerCapabilities`) | 003 | 2026-11-25 |
| virattt/ai-hedge-fund · HKUDS/Vibe-Trading · ValueCell-ai/valuecell · ZhuLinsen/daily_stock_analysis · ariadng/metatrader-mcp-server | GitHub OSS refs | MIT / Apache-2.0 | Execution, risk, data resilience, WS quote streaming | **Clean-room pattern references** (`advance()`, `Mandate`, `HALT`, `BookMismatch`, `ClampEvent`, 3-step normalizer, `CircuitBreaker`, `QuoteServer` WS, MT5 hedging `position=ticket`) | 003 | 2026-11-25 |
| Commercial Market Data Vendors (Twelve Data, Polygon/Massive, Databento, Tiingo, EODHD, Finnhub) | Vendor APIs | Commercial SaaS tiers | Multi-tenant historical & live candles | **Deferred to v2** (commercial display/redistribution tiers cost $399–$2,500+/mo; Dukascopy/HistData/OANDA forbid SaaS redistribution). v1 uses user's own MT5 EA market ingest (`POST /ingest/market`), owner `/rates`, and CSV/Parquet OHLCV import behind `MarketDataSource` | 003 | 2026-11-25 |
| modelcontextprotocol/python-sdk (`FastMCP`) | https://github.com/modelcontextprotocol/python-sdk | MIT | Official Python MCP SDK (Streamable HTTP + stdio) | **Adopted candidate** for `journal-ai` MCP server (`004`); supports Streamable HTTP, `stdio`, and tool annotations | 004 | 2026-11-25 |
| alpacahq/alpaca-mcp-server | https://github.com/alpacahq/alpaca-mcp-server | MIT | Official Alpaca MCP server (`FastMCP`) | **Architecture reference:** `TrustBoundaryMiddleware` (`api_structured` vs `external_text`), `HostOriginGuardMiddleware` (DNS-rebinding protection), OpenAPI allowlist + curated overrides (`004` adapts security middlewares without static process keys) | 004 | 2026-11-25 |
| christospappas/ibkr-mcp | https://github.com/christospappas/ibkr-mcp | MIT (`LICENSE`) / ISC (`package.json`) | Strictly read-only IBKR MCP server | **Architecture reference:** read-only default (`readOnlyHint=True`, zero order-entry tools registered), strict temporal filter validation (`.strict()` + `.refine()`), dual `content` + `structuredContent` output | 004 | 2026-11-25 |
| LuxAlgo/trade-journal | https://github.com/LuxAlgo/trade-journal | MIT + `TRADEMARKS.md` | Self-hosted trade journal + `@luxalgo/journal-core` | **Architecture/domain reference:** immutable `Execution` → stable `RoundTrip` key preserving human notes across re-syncs, `executionHash` SHA-256 dedupe, `mt5DealsAdapter`, strict `ai-scope` context (explicit filters, multi-currency split) | 002, 004 | 2026-11-25 |
| Qoyyuum/mcp-metatrader5-server | https://github.com/Qoyyuum/mcp-metatrader5-server | None on disk (README claims MIT) | Monolithic MT5 MCP server | **Do not copy code** (no `LICENSE` file on disk). Domain reference only: `OrderRequest` per-action validation, `filling_mode` bitmask, `TRADE_RETCODE_*` catalog | 003 | 2026-11-25 |
| ZhuLinsen/daily_stock_analysis | https://github.com/ZhuLinsen/daily_stock_analysis | MIT + Apache-2.0 (`screening/`) | Scheduled analysis & read-only MCP (`McpReadOnlySurface`) | **Architecture reference:** `McpReadOnlySurface`, output secret redaction (`redact_external_tool_result`), `stderr`-only logging, 4-step async job tools (`start_*` / `get_status` / `get_latest_*`), `CircuitBreaker`, `data_quality` | 003, 004, 007 | 2026-11-25 |
| AI4Finance-Foundation/FinRobot (`finrobot_desktop` V2) | https://github.com/AI4Finance-Foundation/FinRobot | Apache-2.0 + `TRADEMARK_POLICY.md` | Verifiable financial AI platform | **Architecture reference:** `audit_narrative_numeric_grounding`, `enforce_artifact_contract`, `<untrusted_*>` input sanitization, structural JSON compaction | 004, 007 | 2026-11-25 |
| TauricResearch/TradingAgents | https://github.com/TauricResearch/TradingAgents | Apache-2.0 | Traceable research CLI (`v1.0.1` TS) | **Architecture reference:** `EvidenceStore` (`e1..eN` + `{"ref": "eN", "path": "..."}` numeric citation enforcement) and ex-post `Memory`/`settlement` scoring against real outcomes | 004, 007 | 2026-11-25 |
| HKUDS/Vibe-Trading | https://github.com/HKUDS/Vibe-Trading | MIT + `NOTICE` | Quant research, `ShadowAccount`, MCP (`FastMCP`) | **Architecture reference:** `ShadowAccount` deterministic PnL attribution (noise/missed/overtrading), `_ToolPolicyMiddleware`, `_HostGuardMiddleware`, zero order-entry tools on public MCP | 003, 004 | 2026-11-25 |
| virattt/dexter | https://github.com/virattt/dexter | None on disk (`README` claims MIT; no `LICENSE` file) | Deep financial research agent (`TS`/`Bun`) | **Do not copy code** (no `LICENSE` file on disk). Clean-room pattern reference only: 3-tier context compaction + `memory_flush`, `partitionToolCalls` (read parallel / mutate serial), rubric contradiction veto | 004, 007 | 2026-11-25 |
| microsoft/qlib | https://github.com/microsoft/qlib | MIT | Quantitative ML investment platform | **Lab/pattern candidate:** `DataHandlerLP` (`DK_I`/`DK_L` fit-on-train-only), AST `expression_parser.py`, MongoDB `TaskManager`; not embedded directly in FastAPI due to global state | 006 | 2026-11-25 |
| microsoft/RD-Agent | https://github.com/microsoft/RD-Agent | MIT | Automated quant R&D agent loop | **Lab/pattern candidate:** `Trace` DAG (`Hypothesis` → `Experiment` → `Feedback` + SOTA), `LinearThompsonTwoArm`, `corr >= 0.99` factor dedupe, Docker sandbox (`_resolve_workspace_path`) | 006 | 2026-11-25 |
| ICT-FinD-Lab/alphagen | https://github.com/ICT-FinD-Lab/alphagen | None on disk | RL formulaic alpha mining | **Do not copy code** (no `LICENSE` file). Conceptual reference only: closed typed AST (`ExpressionBuilder`) avoiding `eval()` | 006 | 2026-11-25 |
| shiyu-coder/Kronos | https://github.com/shiyu-coder/Kronos | MIT code (HF weights separate; `Kronos-large` closed) | K-line candlestick foundation model | **Lab-only batch candidate:** synthetic scenario generation / volatility percentiles; avoid `finetune_csv` future-leakage bug and never run in MQL5/tick live | 006 | 2026-11-25 |
| Ezee-Kits/FOREX-TRADING-BOT | https://github.com/Ezee-Kits/FOREX-TRADING-BOT | MIT | LightGBM + Optuna + SHAP + MT5 prototype | **Domain reference only** (monolithic code with CV leakage/bugs): ATR triple-barrier, cross-fold SHAP stability ratio, `spread / SL_distance <= 0.15` | 006 | 2026-11-25 |
| Anaswar-ash/MT5-PY-AI-Tbot | https://github.com/Anaswar-ash/MT5-PY-AI-Tbot | MIT | Python → ONNX → MQL5 EA tutorial | **Concept reference only** (has `ZipMap` mismatch and tick-level bugs): `sklearn` `Pipeline` + `skl2onnx` (`zipmap=False`) → MQL5 `#resource` `OnnxCreateFromBuffer` on closed bars | 005, 006 | 2026-11-25 |
| openbq-org/OpenBB | https://github.com/openbq-org/OpenBB | Apache-2.0 (V5; verify pinned tag) | Open Data Platform for fundamentals/market/agents | **Candidate** for `007` unified market/fundamental data gateway | 007 | 2026-11-25 |
| dgunning/edgartools | https://github.com/dgunning/edgartools | MIT | SEC EDGAR parser (10-K/10-Q/XBRL/13F/Form 4) | **Adopted candidate** for US fundamental data ingestion in `007` | 007 | 2026-11-25 |
| ProsusAI/finBERT | https://github.com/ProsusAI/finBERT | Apache-2.0 | Financial BERT sentiment classifier | **Adopted candidate** for low-cost batch financial news sentiment scoring in `007` | 007 | 2026-11-25 |
| skfolio/skfolio · dcajasn/Riskfolio-Lib · PyPortfolio/PyPortfolioOpt | https://github.com/skfolio/skfolio | BSD-3-Clause / BSD-3-Clause / MIT | Portfolio optimization (CV, CVaR/CDaR, Black-Litterman) | **Adopted candidates** for deterministic portfolio allocation in `007` | 007 | 2026-11-25 |
| wangzhe3224/valueinvest | https://github.com/wangzhe3224/valueinvest | MIT in `pyproject.toml` (no `LICENSE` file on disk) | Agent-oriented value investing formulas | **Clean-room reference:** `BaseValuation` (`FieldRequirement`, `applicability`, `is_reliable`), `true_fcf = fcf - sbc`, `freshness.py` | 007 | 2026-11-25 |
| RiskLabAI/RiskLabAI.py | https://github.com/RiskLabAI/RiskLabAI.py | BSD-3-Clause | Deflated Sharpe Ratio (DSR), Probabilistic Sharpe Ratio (PSR), selection-bias & purged walk-forward conventions | **Clean-room pure-Python/NumPy implementation** for `PeriodStabilityReport` (`backtester` remains `stdlib` + `numpy` only, zero `scipy`/GPL/AGPL/Commons-Clause runtime dependencies) | 010 | 2026-12-17 |
| Spec 014 Clean-Room DSL AST & Causal Indicator Engine (vs `RestrictedPython` / `simpleeval` / `TA-Lib` / `pandas-ta`) | Internal (`services/strategies/src/strategies_service/domain/`) | Own clean-room code (`stdlib`-only; rejected refs: ZPL-2.1 / MIT / BSD / MIT) | Typed `StrategyDefinition` JSON AST + 10 causal OHLCV indicators (`EMA`, `SMA`, `RSI`, `ATR`, `ADX`, `BollingerBands`, `DonchianChannel`, `MACD`, `SessionRangeBox`, `HigherTimeframeEMA`) | **Adopted (SaaS-safe):** zero GPL/AGPL/Commons-Clause/TA-Lib taint, zero `eval()`/`exec()`, zero external indicator libraries in `strategies/domain/` (`RestrictedPython`, `simpleeval`, `TA-Lib`, `pandas-ta` rejected for production domain) | 014 | 2026-12-18 |

### MT5 EA bridge research summary (spec 002, task 1)

- No maintained, permissively licensed open-source MQL5 EA that pushes deals to a REST API with
  retry/queue was found. All REST/ZeroMQ bridges found need a DLL or a server-side process, or
  use GPL or no license. Nothing is adopted as a dependency.
- Decision: Task 7 writes the EA from scratch on native `WebRequest` (no DLL, so no
  "Allow DLL imports"), with its own small JSON serializer (the payload is flat: deals and
  heartbeat, so string building plus escaping suffices) and a file queue with exponential backoff.
- **Reusable snippets for Task 7: none.** Do not copy code from the GPL-3.0 repo, nor from
  repos/pages with no stated license (DevRico003/mt5-rest-api, MQL5 CodeBase 62735, Connexus). Only
  Apache-2.0 (mql-zmq) and MIT (mtapi) code could be reused with attribution, and neither is
  relevant to a WebRequest EA. MQL5 documentation examples of `WebRequest`, `HistorySelect` and
  `OnTradeTransaction` are used as API reference only.
- Caveats: `WebRequest` needs the URL whitelisted in terminal options, is synchronous and
  unavailable in indicators/some tester modes; the POST body must be passed as a `char[]` with an
  explicit `Content-Type: application/json` header.
- Not verified: licenses of mikha-dev/mt5-rest and cyrus13/rest-mql; the full pricing of MetaApi.

## Candidates to evaluate

| Area | Candidates | Spec |
|---|---|---|
| Backtest & live engine | Detailed benchmarking of `NautilusTrader` vs `QuantConnect/Lean` inside `trading-ai-lab` | 003 |
| Live execution | `NautilusTrader` IBKR adapter vs `ib_async` + MT5 EA command channel | 003 |
| Market data vendors | Paid/commercial FX, equities and fundamentals vendors with SaaS redistribution rights | 003, 007 |
| AI journaling | `modelcontextprotocol/python-sdk` Streamable HTTP auth + behavioral leak rules | 004 |
| ML & TSFMs | `RiskLabAI` / `lightgbm` / `skl2onnx` + `Kronos`/`TimesFM` benchmarks in `trading-ai-lab` | 006 |
| Long-term & sentiment | `OpenBB` V5 tag audit, `edgartools`, `ProsusAI/finBERT`, `skfolio`, `Riskfolio-Lib`, `langchain-ai/langgraph` | 007 |
