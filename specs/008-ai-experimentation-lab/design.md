# 008 — Isolated AI & Quant Experimentation Lab (`trading-ai-lab`) (design)

- **Status:** draft
- **Date:** 2026-11-25
- **Repos:** backend (this doc) · frontend counterpart: `none` · sibling workspace: `../trading-ai-lab/`
- **Services touched:** none inside `Trading-bot-backend` or `trading-bot-frontend`

## 1. Intent

Provide a physically and legally **isolated experimentation workspace (`trading-ai-lab`)** outside
`Trading-bot-backend` and `trading-bot-frontend` where we can clone, benchmark, stress-test, and
prototype third-party AI/ML/trading repositories — especially those with restrictive SaaS licenses
(`GPL-3.0`, `AGPL-3.0`, `Commons Clause`, or missing `LICENSE` files) or heavy ML stacks — without
ever contaminating production SaaS code, dependencies, or CI guards.

## 2. Goals, non-goals, anti-goals

**Goals**
- Separate sibling repository (`../trading-ai-lab/`) with its own `.venv`, `.gitignore`, and `sandbox/` (never committed).
- Maintain verified source-code architectural teardowns in `trading-ai-lab/docs/repos/` (24 repositories documented as of 2026-11-25) and benchmark scripts for candidate engines (`NautilusTrader` vs `Lean`, `Kronos`, `qlib`, `RD-Agent`, `FreqAI`).
- Enforce a clear **graduation path** from lab experiments into `Trading-bot-backend`:
  1. Benchmark / validate value in `trading-ai-lab/sandbox/`.
  2. Audit license & multi-tenant fit in `Trading-bot-backend/docs/integrations/README.md`.
  3. Open or update a spec in `Trading-bot-backend/specs/` (`003`, `004`, `006`, `007`).
  4. Reimplement clean-room inside hexagonal service layers (`adapters -> application -> domain`) if source license is incompatible, or wrap behind a port if compatible.

**Non-goals** — deploying `trading-ai-lab` in production SaaS containers; serving live user traffic or storing real broker credentials/private user reports in the lab.

**Anti-goals** — importing any module from `trading-ai-lab/` into `Trading-bot-backend` or `trading-bot-frontend`; sharing `.venv` or `node_modules` between the lab and production repos; committing third-party `sandbox/` clones or model weights into Git.

## 3. Constraints

- Must never weaken `Trading-bot-backend` guards (`tests/test_repository_hygiene.py`, `tests/test_no_fake_data_guard.py`, per-service `test_architecture.py`, `.githooks/pre-push`).
- Any repository tagged `🔴` in `trading-ai-lab/README.md` (`freqtrade`, `lumibot`, `vectorbt`, `backtesting.py`, `dexter`, `AI-Trader`, `alphagen`, `mcp-metatrader5-server`) is strictly quarantined to `sandbox/` for conceptual study and benchmarking only.
- Experiments must use sample/public market data or anonymized fixtures, never production user data or live broker secrets.

## 4. Research

Initial repository audit and 24 deep-dive reports completed in `../trading-ai-lab/README.md` and
`../trading-ai-lab/docs/repos/*.md`.

## 5. Approaches

1. **Separate sibling Git repository (`../trading-ai-lab/`)** *(chosen)*: zero impact on backend/frontend CI, `.venv`, Docker builds, or license compliance; entire lab or individual `sandbox/*` clones can be deleted at any time with zero Git history residue.
2. **An `experiments/` directory inside `Trading-bot-backend` and `trading-bot-frontend`:** rejected because it risks leaking GPL/AGPL dependencies into `pyproject.toml`/`package.json`, conflicts with Ruff/pytest/architecture/no-fake-data guards, and violates ADR 0003 repository discipline.

## 6. Design

```text
Trading/                         # parent workspace folder (not a git repo)
├── Trading-bot-backend/         # production SaaS microservices (hexagonal, MIT/Apache/BSD/LGPL-safe)
├── trading-bot-frontend/        # production Nuxt 3 web app
└── trading-ai-lab/              # isolated experimentation repo (git-ignored sandbox/ + .venv/)
    ├── README.md                # quarantine rules + index of 24 deep architectural reports
    ├── .gitignore               # ignores sandbox/, .venv/, *.onnx, *.pt, data/raw/, data/private/
    ├── docs/repos/              # per-repo architectural analyses
    ├── sandbox/                 # local-only clones of 3rd-party repos for testing
    └── experiments/             # reproducible benchmarks (003 engines, 006 ML/ONNX, 007 agents)
```

## 7. Open questions

- Whether to run `git init` in `trading-ai-lab/` now and keep it as a private local/GitHub repo.
- Which first two benchmark harnesses to build in `experiments/`: (`003` `NautilusTrader` vs `Lean` on MT5 sample candles, and `006` `LightGBM` triple-barrier → `.onnx` parity test).

## 8. Done when

`trading-ai-lab` runs isolated benchmarks (`NautilusTrader`, `qlib`, `Kronos`, ONNX export) in its
own `.venv` while `Trading-bot-backend` and `trading-bot-frontend` remain 100% clean of copyleft,
unlicensed code, and experimental dependencies.
