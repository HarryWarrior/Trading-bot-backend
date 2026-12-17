# 009 — Observability: Structured Logging, Request Tracing & User Audit Trail (design)

- **Status:** draft
- **Date:** 2026-12-17
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/009-observability-ui/design.md`
- **Services touched:** `libs/shared` (`trading_shared`), `auth`, `journal`, `analytics`, `mt5`, `mt5-bridge`, `strategies`, `backtester`, `execution`, new `audit` (`audit_db`, port `8010`), and future services (`journal-ai`, `ml-lab`, `market-intel`, `research-agents`)
- **Depends on:** 001 (multi-service architecture & error envelope), 002 (`mt5-bridge`)
- **Related specs:** [003](../003-strategy-backtest-live/design.md) (`SessionRecord` SHA-256 execution ledger)

## 1. Intent

Today all backend services emit plain-text logs via `trading_shared.logging.configure_logging` (`%(asctime)s %(levelname)s %(name)s %(message)s`), `RequestIdMiddleware` stores `request_id` only in ASGI `scope["state"]` without binding it to logging context or propagating it across service-to-service `httpx` calls, and `ErrorResponse` omits `request_id`. When an error crosses service boundaries (`analytics → journal`, `mt5-bridge → journal`, or future `execution → mt5-bridge`), correlating a user-reported failure with backend stacktraces or security actions is manual and error-prone.

This spec defines a **two-level observability architecture**:
- **Level 1 (Implement Now, $0 extra infrastructure):** structured JSON `stdout` logging with `contextvars` and strict secret redaction, end-to-end `X-Request-ID` correlation across HTTP boundaries and error envelopes, and an append-only transversal **User Audit Trail (`audit_events`)** for critical security and operational actions.
- **Level 2 (Documented Production Decision, deferred to Linux/Docker deployment):** an OpenTelemetry + Sentry/GlitchTip + Grafana Loki stack that Level 1 plugs into with zero service rewrites.

## 2. Goals, non-goals, anti-goals

**Goals (Level 1)**
- Single-line JSON structured logging in `trading_shared.logging` backed by `contextvars`, injecting `timestamp`, `level`, `service`, `logger`, `message`, `request_id`, `user_id` (when authenticated), `method`, `path`, `status_code`, `duration_ms`, and `exc_info` on unhandled errors.
- Automatic recursive secret/token/password redaction in structured log fields and message/exception scrubbing.
- End-to-end `X-Request-ID` correlation: `RequestIdMiddleware` binds `request_id` to `contextvars`, echoes `X-Request-ID` on every HTTP response, includes `request_id` in `ErrorResponse`, and a shared outbound `httpx` helper propagates `X-Request-ID` on every service-to-service call.
- Append-only per-`user_id` `audit_events` trail recording critical authentication, bridge token, and live-trading control events (`auth.*`, `mt5_bridge.*`, `execution.*`), with read-only user and admin query endpoints and TTL retention.
- Forward-compatible schema and hook points (`trace_id`, `span_id`, `stdout` JSON, `request_id` tags) so Level 2 tools attach without rewriting business logic or services.

**Non-goals (Level 1)**
- Deploying or operating external observability infrastructure (Loki, Promtail/Alloy, Tempo, SigNoz, Sentry/GlitchTip, Prometheus/Grafana) during local Windows development.
- Adding OpenTelemetry or Sentry SDK runtime dependencies to services in Level 1.
- Replacing `execution_db`'s cryptographic SHA-256 `SessionRecord` order/reconciliation ledger (`003`).
- High-frequency tick-level or per-candle logging inside strategy/backtest loops.

**Anti-goals**
- Logging plaintext passwords, JWTs, refresh tokens, `X-Service-Key`, MT5 ingest tokens, MongoDB credentials, or raw request bodies.
- Allowing `UPDATE` or `DELETE` APIs over `audit_events` (breaking append-only integrity).
- Blocking an emergency `execution.halt` or MT5 deal ingestion if the audit trail sink is temporarily slow or unreachable.
- Returning `403` instead of `404` when a user queries an `audit_events` resource belonging to another tenant.

## 3. Constraints

- **Hexagonal boundaries (`.agents/rules/architecture.md`):** `contextvars`, JSON formatting, `RequestIdMiddleware`, `ErrorResponse`, and outbound header helpers live in `libs/shared` (`trading_shared`) with zero domain logic. Service domain/application layers never import FastAPI, Starlette, or `httpx`; audit recording in use cases goes through an `AuditRecorder` `Protocol` port.
- **Database ownership:** No service reads another service's MongoDB collections directly; cross-service writes/queries use HTTP + `X-Service-Key` (for internal ingest) or user JWT (for user queries).
- **Multi-tenancy & error safety (`.agents/rules/security.md`):** User queries filter strictly by `user_id`; cross-tenant ID lookups return `404`. Validation details never echo submitted secret values.
- **Envelope stability (`.agents/rules/api-contracts.md`):** Adding optional `request_id: str | None = None` to `ErrorResponse` is backwards-compatible under `/api/v1/`.
- **SaaS-safe licenses only:** All Level 1 and Level 2 selected components use permissive or SaaS-safe licenses (`MIT`, `Apache-2.0`, `BSD`).

## 4. Research (Level 2 stack evaluation)

| Capability | Candidate | License | Fit & Verdict |
|---|---|---|---|
| Distributed tracing | OpenTelemetry (`fastapi`, `httpx`, `pymongo`) -> **SigNoz** or **Grafana Tempo** | Apache-2.0 (OTel, SigNoz) / AGPL-3.0 server-only (Tempo) | **Adopted for Level 2:** vendor-neutral W3C `traceparent`; Tempo/SigNoz run as external infra containers (never linked into SaaS code). |
| Error tracking | **Sentry** (SaaS) or **GlitchTip** (self-hosted) | Sentry BSL (SaaS) / MIT (GlitchTip) | **Adopted for Level 2:** unified FastAPI + Nuxt 3 stacktrace grouping tagged with `request_id` and sanitized `user_id`. |
| Log aggregation | **Grafana Loki + Promtail / Grafana Alloy** (or Fluent Bit) | AGPL-3.0 server-only (Loki/Alloy) / Apache-2.0 (Fluent Bit) | **Adopted for Level 2:** scrapes Docker `json-file` `stdout` zero-touch; Fluent Bit is Apache-2.0 if avoiding AGPL infra. |

*Note: External server binaries (Loki, Tempo, SigNoz) run as separate ops infrastructure and are never imported into `Trading-bot-backend` Python packages.*

## 5. Approaches & decisions

### 5.1 Structured logging & correlation (`libs/shared`)
1. **Standard-library `logging.Formatter` + `contextvars` in `trading_shared` (Chosen):** zero new third-party dependencies, works identically with `logging.getLogger(__name__)` already used across all services, formats single-line JSON to `stdout`, and integrates cleanly with `uvicorn` loggers.
2. **Adopt `structlog` across every service:** cleaner processor pipelines, but requires rewriting logger initialization and call sites across existing services. Rejected under KISS/YAGNI; `trading_shared` formatter gives the exact same JSON schema with zero churn.

### 5.2 Where `audit_events` lives (`audit` service vs `auth` service)
1. **Dedicated `audit` microservice (`audit_db.audit_events`, port `8010`) (Chosen):**
   - Owns `audit_db.audit_events` cleanly under `<service>_db` isolation.
   - Exposes internal `POST /api/v1/audit/events` (`X-Service-Key` guarded, never routed publicly by the gateway) and user/admin read APIs `GET /api/v1/audit/events` and `GET /api/v1/audit/admin/events`.
   - Every service (`auth`, `mt5-bridge`, `execution`, etc.) emits events via a local `AuditRecorder` port backed by `HttpAuditRecorder` in `trading_shared` (or per-service adapter).
   - *Requires ADR* for the new service boundary per `.agents/rules/docs-and-specs.md`.
2. **Host `audit_events` inside `auth` (`auth_db.audit_events`):**
   - Avoids one extra container in local dev because `auth` already runs on port `8001` and owns `auth.*` events.
   - Mixes session/credential storage with operational trading events (`execution.*`, `mt5_bridge.*`), requiring future extraction.
3. **Per-service local audit tables:**
   - Rejected: breaks unified user activity timeline and forces cross-service fan-out on read.

*Note: Because services depend only on the `AuditRecorder` port and HTTP contract, Option 2 remains a reversible fallback if the owner prefers delaying a separate `audit` container (see Section 8).*

## 6. Level 1 Design (To Develop Now, $0 Extra Infra)

### 6.1 Structured JSON Logging (`trading_shared.logging`)
- **Context variables (`trading_shared/context.py`):**
  - `request_id_var: ContextVar[str | None]`
  - `user_id_var: ContextVar[str | None]`
  - `http_method_var: ContextVar[str | None]`
  - `http_path_var: ContextVar[str | None]`
  - `service_name_var: ContextVar[str]` (set once by `configure_logging(level, service_name)`)
- **JSON Log Record Schema (single-line JSON to `stdout`):**
  ```json
  {
    "timestamp": "2026-12-17T01:27:15.123456Z",
    "level": "INFO",
    "service": "analytics",
    "logger": "trading_shared.access",
    "message": "HTTP GET /api/v1/analytics/summary -> 200 (18.4ms)",
    "request_id": "9f8c2e1b4a7d4e2a9c1b0f3e8d7a6c5b",
    "user_id": "usr_01J...",
    "method": "GET",
    "path": "/api/v1/analytics/summary",
    "status_code": 200,
    "duration_ms": 18.42,
    "exc_info": null,
    "trace_id": null,
    "span_id": null
  }
  ```
  - `timestamp`: always UTC ISO 8601 with `Z`.
  - `user_id`, `method`, `path`, `status_code`, `duration_ms`, `exc_info`: included when present (or `null`/omitted consistently; `trace_id` & `span_id` reserved as `null` until Level 2 OTel activation).
  - `exc_info`: formatted traceback string on unhandled errors (`logger.exception(...)`), scrubbed for secrets before serialization.
- **Secret & PII Redaction (`trading_shared/redaction.py`):**
  - Any dict key (case-insensitive substring or exact match) in `{"password", "current_password", "new_password", "token", "access_token", "refresh_token", "ingest_token", "secret", "jwt_secret_key", "api_key", "authorization", "x-service-key", "cookie", "set-cookie", "otp", "mongodb_url"}` inside structured `extra` payloads is replaced recursively with `"[REDACTED]"`.
  - String scrubber applied to `message` and `exc_info` masks:
    - `Bearer <token>` → `Bearer [REDACTED]`
    - `mongodb(+srv)://user:pass@` → `mongodb\1://[REDACTED]@`
    - `X-Service-Key` header values if ever interpolated in exception text.
- **Access Logging (`RequestLoggingMiddleware` or unified HTTP observability middleware):**
  - Emits one structured `INFO` log per completed request with `method`, `path` (path only, never query params containing tokens), `status_code`, `duration_ms` (`time.perf_counter()`), `request_id`, and `user_id`.
  - `GET /health` logs at `DEBUG` (not `INFO`) to keep production `INFO` streams free of probe noise.
  - Configures `uvicorn.error` / `uvicorn.access` (or disables duplicate `uvicorn.access` plain-text lines when middleware logs requests) so 100% of `stdout` lines are valid JSON.

### 6.2 End-to-End `X-Request-ID` Correlation & `ErrorResponse`
- **`RequestIdMiddleware` (`trading_shared.request_id`):**
  - Reads `X-Request-ID` header; accepts only safe printable identifiers matching `^[A-Za-z0-9._-]{1,64}$` (prevents log/header injection), otherwise generates `uuid.uuid4().hex`.
  - Stores in `scope["state"]["request_id"]` AND binds `request_id_var` via `token = request_id_var.set(request_id)` inside a `try ... finally: request_id_var.reset(token)` block.
  - Echoes `X-Request-ID: <request_id>` on every HTTP response (success, validation error, domain error, unhandled 500).
- **Authenticated `user_id` binding:**
  - `trading_shared.auth.current_user_dependency` binds `user_id_var.set(user.id)` upon valid JWT verification (reset in ASGI middleware `finally`).
  - `mt5-bridge`'s `ingest_token_owner` dependency binds `user_id_var.set(token.user_id)` upon valid EA ingest token verification so EA deal ingestion logs carry `user_id`.
- **`ErrorResponse` Contract (`trading_shared.errors`):**
  ```json
  {
    "success": false,
    "error": {
      "code": "INTERNAL_ERROR",
      "message": "Unexpected server error",
      "details": null
    },
    "request_id": "9f8c2e1b4a7d4e2a9c1b0f3e8d7a6c5b"
  }
  ```
  - Add `request_id: str | None = None` to `ErrorResponse`.
  - Expose `render_error(status_code, code, message, details=None, request_id=None)` in `trading_shared.errors` (defaulting `request_id` from `get_request_id()`). Update service-specific error mappers (`register_auth_error_mapping`, `register_bridge_error_mapping`, `register_journal_error_mapping`, `register_analytics_error_mapping`, `register_mt5_error_mapping`) to call `render_error(...)` so domain errors always include `request_id` too.
- **Shared Outbound `httpx` Propagation (`trading_shared.http_client`):**
  - Provide `outbound_trace_headers(extra: Mapping[str, str] | None = None) -> dict[str, str]` and/or `create_async_client(...)` helper using an `httpx` event hook (`request` hook) that injects `X-Request-ID` from `get_request_id()` whenever present (and reserves a hook point for W3C `traceparent` in Level 2).
  - Required across all internal HTTP calls:
    - `analytics -> journal` (`JournalHttpTradeSource`)
    - `mt5-bridge -> journal` (`JournalHttpGateway`)
    - `mt5 -> journal` (ingest adapter)
    - Future services: `backtester/execution -> strategies & mt5-bridge`, `journal-ai -> journal & analytics`, `ml-lab -> strategies`, and any service `-> audit`.

### 6.3 Transversal User Audit Trail (`audit_events`)

#### Domain Entity (`AuditEvent`)
| Field | Type | Constraints / Notes |
|---|---|---|
| `event_id` | `str` (UUIDv4) | Immutable unique event ID |
| `user_id` | `str \| None` | Tenant owner; `None` only for unresolved `auth.sign_in_failed` |
| `actor_role` | `Literal["user", "trader", "admin", "ea_token", "system"]` | Role of caller/actor |
| `service` | `str` | Emitting service (`auth`, `mt5-bridge`, `execution`, ...) |
| `action` | `str` | Dot-namespaced action (see catalog below) |
| `resource_type` | `str` | `session`, `user`, `ingest_token`, `mandate`, `deployment`, `kill_switch` |
| `resource_id` | `str \| None` | Target entity ID (`token_id`, `mandate_id`, `account_login`, etc.) |
| `outcome` | `Literal["success", "failure", "denied"]` | Execution outcome |
| `request_id` | `str \| None` | Correlates directly to JSON logs and `ErrorResponse.request_id` |
| `client_ip` | `str \| None` | Derived from trusted proxy header or socket peer |
| `user_agent` | `str \| None` | Truncated to 256 chars |
| `metadata` | `dict[str, Any]` | Strictly allowlisted non-secret context (e.g., `reason_code`, `email_hash`, `account_ref`, `old_role`, `new_role`, `mandate_limits`) |
| `created_at` | `datetime` | UTC ISO 8601 (`Z`) |

#### Initial Critical Actions Catalog
| Service | Action | Outcome(s) | Key `metadata` (non-secret) |
|---|---|---|---|
| `auth` | `auth.sign_in` | `success` | `session_id` |
| `auth` | `auth.sign_in_failed` | `failure`, `denied` | `reason_code` (`INVALID_CREDENTIALS` / `EMAIL_UNVERIFIED`), `email_hmac` (never raw unknown email) |
| `auth` | `auth.sign_out` | `success` | `session_id` |
| `auth` | `auth.refresh` | `success`, `failure` | `session_id` / `reason_code` |
| `auth` | `auth.password_reset` | `success`, `failure` | `sessions_revoked_count` |
| `auth` | `auth.role_promoted` | `success`, `denied` | `target_user_id`, `old_role`, `new_role`, `promoted_by` |
| `mt5-bridge` | `mt5_bridge.token_created` | `success` | `token_id`, `label`, `scopes` (never plaintext token or hash) |
| `mt5-bridge` | `mt5_bridge.token_revoked` | `success` | `token_id`, `label` |
| `execution` *(003)* | `execution.mandate_created` | `success`, `failure` | `mandate_id`, `deployment_id`, `max_daily_loss`, `allowed_symbols` |
| `execution` *(003)* | `execution.promote_live` | `success`, `denied` | `strategy_id`, `deployment_id`, `paper_trades_count` |
| `execution` *(003)* | `execution.halt` | `success` | `scope` (`global` / `deployment`), `reason` |
| `execution` *(003)* | `execution.resume` | `success`, `denied` | `deployment_id`, `reconciled` |

*Complementing `SessionRecord` (`003`):* `execution_db.session_records` remains the cryptographic SHA-256 hash-chained ledger for trading orders, fills, `ClampEvent`s, and `BookMismatch` reconciliation. `audit_events` records cross-service user security and control-plane actions and links to `execution_db` records via `resource_id` and `request_id`.

#### Ports, Delivery Semantics & Failure Handling
- **Port (`AuditRecorder`):** `async def record(self, event: AuditEventDraft) -> None`.
- **Internal Ingest Endpoint (`audit` service):** `POST /api/v1/audit/events` guarded by `AUDIT_SERVICE_KEY` (`X-Service-Key` header, never exposed via public gateway).
- **Resilience rule:** Audit emission uses a short bounded timeout (`1.5s`). If the `audit` service is temporarily unavailable:
  - Trading safety (`execution.halt`) and MT5 deal ingestion never abort because of audit transport failure; the caller logs a `ERROR`/`CRITICAL` structured JSON event containing the full sanitized audit payload and `request_id` as a durable fallback in `stdout` logs.
  - Sensitive `auth.*` mutations log `WARNING`/`ERROR` on transport failure (configurable `fail_closed` flag if strict compliance mode is later enabled).

#### Read-Only Query Endpoints (Standard `SuccessResponse[Page[AuditEventOut]]`)
- **User Timeline:** `GET /api/v1/audit/events`
  - Auth: JWT (`CurrentUser`). Strictly filters `user_id == current_user.id`.
  - Query params: `Depends(page_params)` (`page`, `page_size`, `sort_by`, `sort_dir`, `q`) plus optional `action`, `service`, `outcome`, `from`, `to` (UTC ISO 8601).
  - Never exposes other users' events (`GET /api/v1/audit/events/{event_id}` returns `404` if not owned by `current_user.id`).
- **Admin Audit Query:** `GET /api/v1/audit/admin/events`
  - Auth: `require_role(..., "admin")`.
  - Additional filters: `user_id`, `request_id`, `action`, `service`, `outcome`, `from`, `to`.
- **No Mutation Endpoints:** `POST` is internal-ingest-only (`X-Service-Key`); no `PUT`/`PATCH`/`DELETE` routes exist on `audit_events`.

#### Data & Retention (`audit_db.audit_events`)
- **Indexes:**
  - `(user_id, created_at desc)` — primary user timeline query.
  - `(request_id)` — support/incident correlation across services.
  - `(action, created_at desc)` and `(service, created_at desc)` — admin security filtering.
  - `event_id` unique index.
  - TTL index on `created_at` with `expireAfterSeconds = AUDIT_RETENTION_DAYS * 86400` (default `AUDIT_RETENTION_DAYS = 365`).

---

## 7. Level 2 Production Decision Checklist (Documented Decision — NOT Implemented in Level 1)

Committed target stack for Linux/Docker production deployment. Level 1's JSON `stdout` schema, `contextvars`, `X-Request-ID`, and `httpx` hook design ensure **zero business-service rewrites** when activating Level 2:

| Pillar | Committed Tooling | Production Activation Scope | Level 1 Compatibility Hook Already Built |
|---|---|---|---|
| **1. Distributed Tracing** | **OpenTelemetry** (`opentelemetry-instrumentation-fastapi`, `httpx`, `pymongo`, W3C `traceparent`) → **SigNoz** or **Grafana Tempo** | Add OTel packages + OTLP exporter env vars (`OTEL_EXPORTER_OTLP_ENDPOINT`) in `libs/shared` & compose/k8s manifests | `outbound_trace_headers` hook point in `httpx` helper; reserved `trace_id` & `span_id` fields in JSON log formatter |
| **2. Error & Stacktrace Tracking** | **Sentry** (SaaS) or **GlitchTip** (self-hosted) across FastAPI services & Nuxt 3 frontend | Enable `sentry-sdk[fastapi,httpx,pymongo]` in `trading_shared` when `SENTRY_DSN` is non-empty, with `before_send` secret scrubber | `request_id` tag from `get_request_id()` and sanitized `user_id` from `contextvars` |
| **3. Centralized Log Aggregation** | **Grafana Loki + Promtail** (or **Grafana Alloy** / **Fluent Bit**) ingesting Docker JSON `stdout` | Deploy log collector daemon reading container `stdout` + configure Loki retention (30d hot SSD, 365d object-store cold) | Single-line UTC JSON `stdout` logs with `service`, `level`, `request_id`, `user_id`, `duration_ms` already emitted in Level 1 |

**Level 2 Readiness Gates (before production launch):**
- [ ] Configure `OTEL_EXPORTER_OTLP_ENDPOINT` and verify W3C `traceparent` spans end-to-end (`frontend → gateway → analytics → journal → mongo`).
- [ ] Enable Sentry/GlitchTip with verified `before_send` scrubbing test (zero tokens/passwords/emails in payloads) and `request_id` tag correlation.
- [ ] Configure Loki/Promtail retention + alert rules (5xx spike, `mt5-bridge` 503 `JOURNAL_UNAVAILABLE`, `execution.halt` triggered, repeated `auth.sign_in_failed`).
- [ ] Export `audit_events` older than hot MongoDB TTL to cold object storage if regulatory/tax retention exceeds `AUDIT_RETENTION_DAYS`.

## 8. Decisions (recommended defaults locked 2026-12-17)

1. **Audit service topology for Level 1:** Standalone `audit` microservice (`audit_db`, **port `8010`**, with **ADR `0006`**), built from `services/_template` for clean `<service>_db` ownership (`8006`–`8008` are used by Spec `003`; `8009` is reserved by `journal-ai` in Spec `004`).
2. **Retention window:** `AUDIT_RETENTION_DAYS = 365` as the default MongoDB TTL on `audit_events.created_at` (with cold object-storage export gated before production launch in Level 2).
3. **Level 2 hosting baseline:** Standardize on **SigNoz** (unified OTel traces/logs/metrics) or **Grafana Tempo + Loki** (or Apache-2.0 **Fluent Bit** if avoiding AGPL ops containers) paired with self-hosted **GlitchTip** (MIT) or **Sentry** SaaS, selected per VPS budget prior to Linux production rollout (zero Level 1 runtime dependencies).

## 9. Done when

**Level 1 acceptance criteria:**
1. Every backend service logs single-line valid JSON to `stdout` containing `timestamp`, `level`, `service`, `request_id`, `user_id` (when authenticated), `method`, `path`, `status_code`, `duration_ms`, and `exc_info` on unhandled 500s.
2. Automated unit tests verify recursive redaction of passwords, JWTs, `X-Service-Key`, MT5 ingest tokens, and MongoDB URIs across normal logs and exception tracebacks.
3. Calling `analytics` (which calls `journal`) or `mt5-bridge` (which calls `journal`) with a client-supplied `X-Request-ID` propagates the exact same `request_id` across both services' JSON logs, echoes `X-Request-ID` on the response header, and embeds `request_id` inside `ErrorResponse` on 4xx/5xx/domain errors.
4. Critical actions (`auth.sign_in`, `auth.sign_in_failed`, `auth.sign_out`, `auth.refresh`, `auth.password_reset`, `auth.role_promoted`, `mt5_bridge.token_created`, `mt5_bridge.token_revoked`) append immutable records to `audit_events` linked by `request_id`.
5. `GET /api/v1/audit/events` returns paginated records scoped strictly to `current_user.id` (cross-tenant ID lookup returns `404`), `GET /api/v1/audit/admin/events` enforces `admin` role, and no update/delete mutation endpoints exist.
6. Architecture tests (`test_architecture.py`), repository hygiene checks, Ruff, and all unit/acceptance suites pass with zero Level 2 external infra required locally.
