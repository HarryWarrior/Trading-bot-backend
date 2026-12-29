# 020 — Multi-Market & Multi-Symbol Strategy Backtesting Implementation Plan (Backend)

**Goal:** Enable one strategy version to run bounded concurrent causal backtests across 1–20 markets with multi-asset `SymbolSpec` defaults, partial-failure resilience, and normalized cross-market aggregation.
**Architecture:** Pure domain entities & aggregation (`domain/models.py`, `domain/batch_metrics.py`), `BacktestBatchRepository` port with InMemory + MongoDB adapters, batch orchestration use cases reusing `RunBacktest` + `ExecuteBacktestJob` under `asyncio.Semaphore(2)`, and REST endpoints under `/api/v1/backtester/batches*`.
**Spec:** `specs/020-multi-market-backtesting/design.md`

## Global constraints

- Hexagonal boundaries: domain & application never import FastAPI, Motor, PyMongo, or pydantic-settings (`test_architecture.py` must stay green).
- Multi-tenant isolation: every query and mutation filters by `user_id`.
- Bounded concurrency: `batch_max_concurrency` default `2`, range `1..4`.
- Pass rule: `total_trades >= 10 and net_profit > 0 and profit_factor >= 1.15`.

---

### Task 1: Multi-asset `SymbolSpec` & cross-market batch domain aggregation (TDD)
- Modify: `services/backtester/src/backtester_service/domain/models.py`, `domain/errors.py`
- Create: `services/backtester/src/backtester_service/domain/batch_metrics.py`, `services/backtester/tests/unit/test_batch_metrics.py`

### Task 2: Batch repository port, InMemory/Mongo adapters & orchestration use cases (TDD)
- Modify: `application/ports/repositories.py`, `adapters/outbound/memory_repositories.py`, `adapters/outbound/mongo_repositories.py`, `application/use_cases/runs.py`, `settings.py`, `bootstrap.py`
- Create: `application/use_cases/batches.py`, `services/backtester/tests/unit/test_batch_use_cases.py`

### Task 3: HTTP schemas, `/batches` routes & integration tests (TDD)
- Modify: `adapters/inbound/http/schemas.py`, `adapters/inbound/http/router.py`
- Create: `services/backtester/tests/integration/test_backtester_batches_api.py`
- Verify: `pytest services/backtester/tests -q`, `ruff check services/backtester`, `ruff format --check services/backtester`
