# 007 — Long-Term Investing, Sentiment & Multi-Agent Research (design)

- **Status:** draft
- **Date:** 2026-11-25
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/007-investing-research-ui/design.md`
- **Services touched:** new `market-intel` (fundamental data, news & FinBERT sentiment); new `research-agents` (multi-agent investment committee & portfolio optimizer); optional `execution` (`003` IBKR/Alpaca rebalancing)
- **Depends on:** 001 (`auth`, `analytics`), optionally 003 (automated IBKR execution) and 004 (`EvidenceStore` / audit concepts)

## 1. Intent

Expand the platform beyond short-term MT5 trading into **long-term investing, fundamental valuation,
news/macro sentiment analysis, and portfolio construction**, combining deterministic financial math
with structured LLM multi-agent debate (*"Models reason, software computes, agents orchestrate,
systems verify"*).

## 2. Goals, non-goals, anti-goals

**Goals**
- **Unified Fundamental & Market Data Layer (`market-intel`):** fetch equities/ETFs prices, SEC filings (`10-K`, `10-Q`, `8-K`, XBRL financials, Form 4 insiders, `13F` institutional holdings) via `OpenBB` (Apache-2.0 V5) and `edgartools` (MIT), protected by `CircuitBreaker` + multi-provider fallback (`daily_stock_analysis` pattern) and explicit `data_quality` + differentiated price/fundamental `freshness` metadata (`valueinvest` pattern).
- **Deterministic Fundamental & Quality Engine:** compute DCF / Reverse DCF, `true_fcf = fcf - sbc`, ROIC vs WACC, Piotroski F-Score, Altman Z-Score, Beneish M-Score, and missing-data-aware reliability contracts (`BaseValuation`: `FieldRequirement`, `applicability: Applicable|Limited|NotApplicable`, proportional weight redistribution).
- **Two-Tier Sentiment Pipeline:**
  - *Tier 1 (fast/cheap batch):* score news headlines and filings with `ProsusAI/finBERT` (`Apache-2.0`) on CPU/GPU worker to build quantitative sentiment time series without paying per-headline LLM token costs.
  - *Tier 2 (on-demand synthesis):* invoke LLMs (`FinGPT` MIT or configured commercial models via dual-tier routing) only for material catalysts, earnings transcripts, and macro summaries.
- **Multi-Agent Investment Committee (`LangGraph`, MIT):**
  - Parallel specialists (Fundamentals, Valuation, Sentiment, Macro) → Adversarial **Bull vs Bear** debate (`TradingAgents` / `ai-hedge-fund` investor mandates) → Deterministic **`RiskOverridePlan`** (`buy → hold → sell` caps, `FinRobot` numeric grounding audit + `EvidenceStore` citations) → Ex-post thesis **settlement** against benchmark (`SPY`).
- **Mathematical Portfolio Allocation:** turn qualitative agent conviction views and fundamental factors into risk-constrained target weights using `PyPortfolioOpt` (Black-Litterman), `Riskfolio-Lib` (CVaR/CDaR), and `skfolio` (scikit-learn temporal CV), with `QuantStats` benchmark tearsheets.

**Non-goals** — intraday/scalping HFT using multi-agent LLM debate (too slow/expensive); providing regulated personalized financial advice; scraping Cloudflare-protected sites with headless Chrome (`MacrotrendsFetcher` pattern explicitly excluded).

**Anti-goals** — letting LLMs calculate DCF/ratios/Sharpe in prose without deterministic software verification; silent zeroing of missing fundamental fields; prompt injection from raw SEC filings (`<untrusted_sec_filing>` isolation required); lookahead contamination in fundamental backtests (must enforce `filing_date_lte` point-in-time queries).

## 3. Constraints

- **Compute vs Reason boundary (`FinRobot` principle):** every financial ratio, DCF valuation, sentiment score, and portfolio weight is computed deterministically in Python; LLMs receive structured evidence (`EvidenceStore` refs) and untrusted text inside explicit sanitization tags.
- **Point-in-time integrity:** historical research/backtests of fundamental theses must filter filings strictly by `filing_date <= simulation_date` (`ai-hedge-fund` `blind=True` rule).
- **Async execution:** multi-agent committee runs take tens of seconds and must run via async jobs (4-step polling or SSE decoupled from the FastAPI request handler, `valuecell`/`daily_stock_analysis` pattern) with cooperative timeout budgets.
- **SaaS compliance & disclaimer:** outputs are research/decision-support workspaces; never present automated advice as licensed advisory; verify pinned `OpenBB` V5 Apache-2.0 tag and commercial data vendor licensing before multi-tenant launch.

## 4. Research

Full teardowns: `../trading-ai-lab/docs/repos/` and [`docs/integrations/README.md`](../../docs/integrations/README.md).

| Candidate | License | Role in `007` | Verdict |
|---|---|---|---|
| `openbq-org/OpenBB` | Apache-2.0 (V5; verify pinned tag) | Unified market, macro & fundamental data platform | **Candidate data layer** |
| `dgunning/edgartools` | MIT | SEC EDGAR `10-K`/`10-Q`/`8-K`/XBRL/Form 4/`13F` parser | **Adopted candidate** |
| `ProsusAI/finBERT` | Apache-2.0 | Fast quantitative news/filing sentiment classification | **Adopted candidate (Tier 1)** |
| `AI4Finance-Foundation/FinGPT` | MIT | Open-weight FinLLM LoRA adapters & forecasting | **Optional Tier 2** |
| `langchain-ai/langgraph` | MIT | Stateful multi-agent graph orchestration (parallel + debate cycles) | **Adopted orchestrator** |
| `skfolio/skfolio` · `dcajasn/Riskfolio-Lib` · `PyPortfolio/PyPortfolioOpt` | BSD-3-Clause / BSD-3-Clause / MIT | Black-Litterman, CVaR/CDaR, factor models, temporal CV | **Adopted portfolio math stack** |
| `TauricResearch/TradingAgents` · `AI4Finance-Foundation/FinRobot` V2 · `virattt/ai-hedge-fund` | Apache-2.0 / Apache-2.0 / MIT | Bull/Bear debate, `EvidenceStore`, `settlement`, `<untrusted_sec_filing>`, `audit_narrative_numeric_grounding`, `blind=True` | **Architecture references** |
| `ZhuLinsen/daily_stock_analysis` | MIT + Apache-2.0 | `CircuitBreaker` provider fallback, `RiskOverridePlan`, 4-level `json_repair` | **Architecture reference** |
| `wangzhe3224/valueinvest` | MIT in `pyproject.toml` (no `LICENSE` file) | `BaseValuation` (`FieldRequirement`, `is_reliable`), `true_fcf`, `freshness.py` | **Clean-room reference only** |

## 5. Approaches

1. **Split into `market-intel` (data + FinBERT + deterministic valuation) and `research-agents` (LangGraph committee + portfolio optimizer)** communicating over HTTP (`intel_db`, `research_db`). Keeps deterministic data/math reusable by `004` (`journal-ai`) and `003` (`strategies`) without pulling LLM orchestration dependencies. **(Recommended)**
2. **Single combined `research-ai` service.** Simpler initially, harder to scale GPU/CPU FinBERT workers independently from LLM I/O workers.

## 6. Design (high-level sketch)

- `market-intel` (planned port `8009` or `8011`, `intel_db`):
  - Endpoints: `/fundamentals/{ticker}` (with `freshness` + `FieldRequirement` reliability status), `/filings/{ticker}`, `/sentiment/{ticker}` (FinBERT time-series + catalysts), `/valuation/{ticker}` (DCF/Reverse DCF/Quality scores).
  - Outbound adapters behind `MarketIntelProvider` port with `CircuitBreaker` fallback chain (`OpenBB`, `edgartools`, commercial vendor).
- `research-agents` (planned port `8012`, `research_db`):
  - Async research jobs (`POST /research/theses`, `GET /research/theses/{id}`, SSE stream) running LangGraph committee: Parallel Analysts → Bull/Bear Debate (configurable rounds, budget cap) → `RiskOverridePlan` → `audit_narrative_numeric_grounding` → Thesis + `EvidenceStore` refs stored in MongoDB → scheduled `settlement` scoring.
  - Portfolio builder (`POST /portfolios/optimize`): fuses Black-Litterman views / factor scores with `skfolio` / `Riskfolio-Lib` risk constraints (`CVaR`, max weight, sector caps) and outputs `QuantStats`-style metrics + optional rebalance plan for `execution` (`003` IBKR).

## 7. Open questions

- Which asset universe first: US equities & ETFs (SEC EDGAR + IBKR) vs global/crypto?
- LLM model policy: user-supplied API keys (BYOK) vs platform-hosted models (OpenAI/Anthropic/DeepSeek/local Ollama) and token quota per SaaS tier?
- Commercial market data vendor selection for multi-tenant redistribution compliance (FMP/Polygon/Tiingo/Databento vs user-provided keys).
- Whether portfolio rebalancing connects directly to `execution` (`003`) or starts as exportable target-weight recommendations.

## 8. Done when

A user enters a ticker or watchlist, inspects deterministic fundamentals with explicit missing-data
reliability and FinBERT sentiment history, runs an async Bull/Bear multi-agent research committee
with grounded `EvidenceStore` citations, optimizes a target portfolio with `skfolio`/`Riskfolio-Lib`,
and tracks the thesis's ex-post benchmark performance in MongoDB.
