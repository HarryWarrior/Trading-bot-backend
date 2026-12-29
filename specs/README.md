# Specs

Every non-trivial piece of work has a spec. Workflow and rules:
[`.agents/rules/docs-and-specs.md`](../.agents/rules/docs-and-specs.md).

```
design (draft) → owner approves (approved) → plan.md → execute with TDD (in-progress) → verify → done
```

- Folder: `specs/NNN-short-slug/` with `design.md` and, after approval, `plan.md`.
- Templates: `.agents/templates/spec-design.md`, `.agents/templates/spec-plan.md`.
- Numbers are shared with `trading-bot-frontend`; the backend design is the source of truth for intent.
- **Next free number: 021.**

## Index

| # | Title | Status | Backend | Frontend |
|---|---|---|---|---|
| 000 | Agents foundation (rules, templates, docs, spec workflow) | done | [design](000-agents-foundation/design.md) · [plan](000-agents-foundation/plan.md) | yes |
| 001 | Real data only: auth, journal, analytics, MT5 services | done | [design](001-service-migration/design.md) | yes |
| 002 | MT5 automatic sync via EA bridge | done | [design](002-mt5-ea-bridge-sync/design.md) · [plan](002-mt5-ea-bridge-sync/plan.md) | yes |
| 003 | Strategy → backtest → paper → live bot | done | [design](003-strategy-backtest-live/design.md) · [plan](003-strategy-backtest-live/plan.md) | yes |
| 004 | AI-filled journal (MCP / API) | draft | [design](004-ai-journal/design.md) | yes |
| 005 | EA distribution, MQL5 Market and selling | draft | [design](005-ea-distribution-and-market/design.md) | no |
| 006 | Quantitative ML, Meta-Labeling & ONNX EA Pipeline | draft | [design](006-ml-strategy-lab/design.md) | yes |
| 007 | Long-Term Investing, Sentiment & Multi-Agent Research | draft | [design](007-long-term-investing-and-agents/design.md) | yes |
| 008 | Isolated AI & Quant Experimentation Lab (`trading-ai-lab`) | draft | [design](008-ai-experimentation-lab/design.md) | no |
| 009 | Observability: Structured Logging, Request Tracing & User Audit Trail | done | [design](009-observability-and-audit-trail/design.md) · [plan](009-observability-and-audit-trail/plan.md) | yes |
| 010 | Backtest Rigor & Lazy Trade Inspector | done | [design](010-backtest-rigor-and-trade-inspector/design.md) · [plan](010-backtest-rigor-and-trade-inspector/plan.md) | yes |
| 011 | Contextual Help, Glossary & Interactive Tutorials | done | [design](011-contextual-help-and-tutorials/design.md) · [plan](011-contextual-help-and-tutorials/plan.md) | yes |
| 012 | History-to-Strategy Draft Extraction, Counterfactual Replay & AI Explainer | draft | [design](012-history-strategy-draft-and-replay/design.md) | yes |
| 013 | Hybrid AI Strategies (ML, DL, RL, GenAI) & Empirical Backtest Benchmarking | draft | [design](013-hybrid-ai-strategies-and-benchmarking/design.md) | yes |
| 014 | Custom Strategy Builder: Declarative Causal Rule Engine | done | [design](014-strategy-builder/design.md) · [plan](014-strategy-builder/plan.md) | yes |
| 015 | Guided Autonomous Strategy Discovery Agent | draft | [design](015-guided-strategy-discovery-agent/design.md) | yes |
| 016 | Universal Strategy-to-Broker-Demo Execution Pipeline, Risk Parity & Drift Monitor | done | [design](016-broker-demo-execution-and-parity/design.md) · [plan](016-broker-demo-execution-and-parity/plan.md) | yes |
| 017 | Autonomous Strategy Self-Exploration & Continuous Improvement Loop | draft | [design](017-continuous-strategy-evolution/design.md) | yes |
| 018 | Hardened Real-Money Live Execution, Cross-Account Promotion & Immutable Legal Risk Disclaimer | done | [design](018-live-real-money-execution-and-disclaimer/design.md) · [plan](018-live-real-money-execution-and-disclaimer/plan.md) | yes |
| 019 | Institutional UI Design System, `transitions.dev` Motion & Atmospheric Trading Visuals | done | none (frontend design system) | yes |
| 020 | Multi-Market & Multi-Symbol Strategy Backtesting | done | [design](020-multi-market-backtesting/design.md) · [plan](020-multi-market-backtesting/plan.md) | yes |

## Backlog

- **EA server-timezone fix (follow-up of 002, tracked in 005):** the EA converts deal times with one current UTC offset, so a backfill spanning a DST change is off by 1 h. Replace it with a server-timezone rule like the `mt5` service's ZoneConverter, ideally converted server-side.
