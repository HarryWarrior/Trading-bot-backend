# 009 — Observability: Structured Logging, Request Tracing & User Audit Trail Implementation Plan

**Goal:** Implement Level 1 structured JSON logging with automatic secret redaction, end-to-end `X-Request-ID` propagation across HTTP boundaries and error envelopes, and an append-only multi-tenant `audit` microservice (`audit_db`, port `8010`).
**Architecture:** Cross-cutting correlation (`contextvars`), JSON log formatting, secret redaction, `ErrorResponse.request_id`, outbound `httpx` trace propagation, and `AuditRecorder` live in `libs/shared` (`trading_shared`). The standalone hexagonal `services/audit` microservice owns `audit_db.audit_events` and exposes internal service-key ingest plus JWT-scoped user/admin read endpoints, while existing services wire `service_name`, `render_error`, `outbound_trace_headers`/`create_async_client`, and `AuditRecorder`.
**Spec:** [`specs/009-observability-and-audit-trail/design.md`](design.md) · **ADR:** [`docs/adr/0006-observability-and-audit-service.md`](../../docs/adr/0006-observability-and-audit-service.md)

## Global constraints

- Hexagonal rule: `adapters -> application -> domain`; domain and application layers never import FastAPI, Starlette, Motor, PyMongo, `pydantic-settings`, or `httpx`.
- `X-Request-ID` must match `^[A-Za-z0-9._-]{1,64}$`, otherwise generate `uuid.uuid4().hex`; always echo on every HTTP response.
- `ErrorResponse`: `{ success: false, error: { code, message, details }, request_id: str | None }`.
- Zero plaintext secrets (`password`, `token`, `secret`, `api_key`, `authorization`, `x-service-key`, `cookie`, `otp`, `mongodb_url`, `Bearer ...`, `mongodb(+srv)://user:pass@`) in logs or audit metadata.
- `audit_events` is append-only (`POST /api/v1/audit/events` via `X-Service-Key` using `hmac.compare_digest`, fail-closed); no `PUT`, `PATCH`, or `DELETE` routes.
- Multi-tenancy: `GET /api/v1/audit/events` strictly filters `user_id == current_user.id`; `GET /api/v1/audit/events/{event_id}` returns `404` on missing or cross-tenant lookup.
- Resilience: `HttpAuditRecorder` uses a `1.5s` bounded timeout and never raises on transport/HTTP failures (logs a sanitized JSON `ERROR` fallback instead).

## Review focus

- Log/header injection via malformed `X-Request-ID` values (newlines, spaces, oversized strings).
- `token_id` in safe metadata not colliding with `token` secret redaction while `access_token`, `refresh_token`, `ingest_token`, `password`, `X-Service-Key`, and MongoDB URIs are redacted.
- `ContextVar` leakage across async requests (always reset in middleware `finally`).
- Cross-tenant `404` isolation on `audit_events` and fail-closed `AUDIT_SERVICE_KEY` verification.
- `execution.halt` and MT5 deal ingestion remaining non-blocking when `audit` is unreachable.

---

### Task 1: Plan & ADR 0006

**Files:**
- Create: `specs/009-observability-and-audit-trail/plan.md`
- Create: `docs/adr/0006-observability-and-audit-service.md`

- [x] **Step 1:** Author `specs/009-observability-and-audit-trail/plan.md` and `docs/adr/0006-observability-and-audit-service.md` following repo templates.

---

### Task 2: `trading_shared` Observability, Redaction, Error Contract & Audit Client (`libs/shared`)

**Files:**
- Modify: `libs/shared/pyproject.toml`
- Create: `libs/shared/src/trading_shared/context.py`
- Create: `libs/shared/src/trading_shared/redaction.py`
- Modify: `libs/shared/src/trading_shared/logging.py`
- Modify: `libs/shared/src/trading_shared/request_id.py`
- Modify: `libs/shared/src/trading_shared/auth.py`
- Modify: `libs/shared/src/trading_shared/errors.py`
- Create: `libs/shared/src/trading_shared/http_client.py`
- Create: `libs/shared/src/trading_shared/audit.py`
- Test: `libs/shared/tests/test_context.py`
- Test: `libs/shared/tests/test_redaction.py`
- Test: `libs/shared/tests/test_logging.py`
- Test: `libs/shared/tests/test_request_id.py`
- Test: `libs/shared/tests/test_errors.py`
- Test: `libs/shared/tests/test_auth.py`
- Test: `libs/shared/tests/test_http_client.py`
- Test: `libs/shared/tests/test_audit_client.py`

**Interfaces:**
- `context.py`: `request_id_var`, `user_id_var`, `http_method_var`, `http_path_var`, `service_name_var`, `client_ip_var`, `user_agent_var`, getters/setters (`get_request_id`, `set_request_id`, `get_user_id`, `set_user_id`, `set_service_name`, etc.).
- `redaction.py`: `redact_value`, `redact_mapping`, `scrub_string`.
- `logging.py`: `JsonFormatter`, `configure_logging(level: str, service_name: str = "service")`.
- `request_id.py`: `RequestIdMiddleware` validating `^[A-Za-z0-9._-]{1,64}$`, binding/resetting contextvars, emitting `trading_shared.access` JSON log (`DEBUG` for `GET /health`, `INFO` otherwise).
- `errors.py`: `ErrorResponse.request_id`, `render_error(status_code, code, message, details=None, request_id=None)`.
- `http_client.py`: `outbound_trace_headers`, `create_async_client`.
- `audit.py`: `AuditEventDraft`, `AuditRecorder`, `NoOpAuditRecorder`, `HttpAuditRecorder`.

- [x] **Step 1:** Write failing unit tests across `libs/shared/tests/` for contextvars, redaction, JSON logging, request ID validation/access log, `ErrorResponse.request_id`, `user_id_var` binding, `http_client`, and `HttpAuditRecorder`.
- [x] **Step 2:** Run `pytest libs/shared/tests` → FAIL.
- [x] **Step 3:** Implement all `libs/shared` modules.
- [x] **Step 4:** Run `pytest libs/shared/tests -v` → PASS. Ruff clean.

---

### Task 3: New Hexagonal Microservice `services/audit` (`audit_service`, port `8010`)

**Files:**
- Create: `services/audit/` (copied from `services/_template/`, `Item` removed)
- Create: `services/audit/src/audit_service/domain/audit_event.py`, `domain/errors.py`
- Create: `services/audit/src/audit_service/application/ports/audit_repository.py`
- Create: `services/audit/src/audit_service/application/use_cases/record_audit_event.py`, `get_audit_event.py`, `list_user_audit_events.py`, `admin_list_audit_events.py`
- Create: `services/audit/src/audit_service/adapters/outbound/memory_audit_repository.py`, `mongo_audit_repository.py`
- Create: `services/audit/src/audit_service/adapters/inbound/http/schemas.py`, `router.py`
- Create: `services/audit/src/audit_service/settings.py`, `bootstrap.py`, `main.py`, `.env.example`, `pyproject.toml`, `Dockerfile`, `README.md`
- Test: `services/audit/tests/unit/test_architecture.py`, `test_audit_event.py`, `test_use_cases.py`
- Test: `services/audit/tests/integration/test_mongo_repository.py`, `test_http.py`

- [x] **Step 1:** Write failing unit and integration tests for `AuditEvent`, use cases (multi-tenant `404`, admin filters, append-only), `MongoAuditRepository` indexes + TTL, and HTTP endpoints (`POST /events` with `X-Service-Key`, `GET /events`, `GET /events/{event_id}`, `GET /admin/events`, absence of `PUT`/`PATCH`/`DELETE`).
- [x] **Step 2:** Implement `services/audit` layers and install editable into `.venv`.
- [x] **Step 3:** Run `pytest services/audit/tests -v` → PASS.

---

### Task 4: Wire Observability & Audit Emission Across All 8 Existing Services

**Files:**
- Modify: `services/*/src/*_service/main.py` (`configure_logging(settings.log_level, service_name=settings.service_name)`)
- Modify: `services/*/src/*_service/adapters/inbound/http/router.py` (`register_*_error_mapping` using `render_error`)
- Modify: outbound HTTP clients in `analytics`, `mt5`, `mt5-bridge`, `backtester`, `execution` (`create_async_client` / `outbound_trace_headers`)
- Modify: `services/mt5-bridge/src/mt5_bridge_service/adapters/inbound/http/token_auth.py` (`set_user_id(token.user_id)`)
- Modify: `auth`, `mt5-bridge`, `execution` settings, bootstrap, use cases, and tests to emit `AuditEventDraft` via `AuditRecorder`
- Modify: `services/*/.env.example`, `pyproject.toml`, `scripts/dev.ps1`, `deploy/docker-compose.yml`, `deploy/traefik/dynamic.yml`, `docs/services-catalog.md`, `docs/CHANGELOG.md`, `specs/009-observability-and-audit-trail/design.md`, `specs/README.md`

- [x] **Step 1:** Write unit/integration tests for `request_id` on domain errors, outbound `X-Request-ID` propagation, `ingest_token_owner` `user_id_var` binding, and audit event emission in `auth`, `mt5-bridge`, and `execution` (including non-blocking `execution.halt` when audit fails).
- [x] **Step 2:** Wire changes across all 8 services and deployment/docs files.
- [x] **Step 3:** Run per-service tests → PASS.

---

### Task 5: Cross-Service Acceptance Suite & Final Verification

**Files:**
- Modify: `tests/acceptance_services/harness.py` (include `audit` app in stack)
- Create: `tests/acceptance_services/test_observability_and_audit.py`

- [x] **Step 1:** Write `tests/acceptance_services/test_observability_and_audit.py` verifying cross-service `X-Request-ID` propagation, `ErrorResponse.request_id`, JSON stdout logs + secret redaction, and `audit` append-only + multi-tenant `404` + admin query.
- [x] **Step 2:** Run full test suite (`pytest libs/shared/tests services tests -q -rs`) and Ruff (`ruff check . && ruff format --check .`) → 0 failures, 0 skipped, 0 lint/format issues.
- [x] **Step 3:** Update spec status to `done` in `specs/009-observability-and-audit-trail/design.md` and `specs/README.md`.
