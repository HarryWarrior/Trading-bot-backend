# Strategies service (`strategies`, port 8006)

Versioned strategy catalog, JSON parameter validation, and single-source closed-bar causal
signal evaluation shared by `backtester` and `execution` (Spec 003, ADR 0005).

## API (prefix `/api/v1/strategies`, standard envelope)

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/catalog` | JWT | Curated strategies + param schemas |
| GET | `/builder/catalog` | JWT | 14 indicators, 10 operators, limits, 7 Starter Blueprints |
| POST | `/builder/validate` | JWT | Validate DSL AST, compute warmup_bars, SHA-256, EN/ES summary |
| POST | `` | JWT | Create template or `custom_dsl` strategy + initial version v1 |
| GET | `` | JWT | Paginated user strategies (`page`, `page_size`, `q`) |
| GET | `/{strategy_id}` | JWT | Strategy + all versions |
| POST | `/{strategy_id}/versions` | JWT | Create new validated immutable version |
| GET | `/{strategy_id}/versions` | JWT | List versions |
| POST | `/{strategy_id}/versions/{version_id}/evaluate` | JWT | Causal closed-bar evaluation |
| POST | `/{strategy_id}/versions/{version_id}/promotion-readiness` | JWT | Verify Spec 010 rigor checks against `backtester` |
| GET | `/{strategy_id}/versions/{version_id}/export` | JWT | Export portable strategy version JSON (`custom_dsl` & `template`) |
| GET | `/internal/resolve` | `X-Service-Key` | Resolve version for `backtester` / `execution` |
| GET | `/internal/promotion-readiness` | `X-Service-Key` | Internal promotion gate check for `execution` |
| POST | `/internal/evaluate` | `X-Service-Key` | Live/paper cycle evaluation |
| POST | `/internal/signals` | `X-Service-Key` | Causal series signals for `backtester` |

## Run & test

```bash
pip install -e libs/shared -e "services/strategies[dev]"
pytest services/strategies/tests
```
