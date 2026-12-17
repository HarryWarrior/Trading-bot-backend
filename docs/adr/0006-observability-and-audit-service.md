# 0006 — Observability Baseline and Dedicated `audit` Microservice

- **Status:** accepted
- **Date:** 2026-12-17
- **Spec:** `specs/009-observability-and-audit-trail/`

## Context

Prior to Spec `009`, backend services emitted plain-text logs via `logging.basicConfig`, `RequestIdMiddleware` stored `request_id` only in ASGI `scope["state"]` without binding it to logging context or propagating it over outbound `httpx` calls, `ErrorResponse` omitted `request_id`, and security/control-plane actions (`auth.*`, `mt5_bridge.*`, `execution.*`) lacked a unified append-only user audit timeline.

We evaluated two hosting options for `audit_events` and two logging approaches:
1. **Audit topology:** Hosting `audit_events` inside `auth` (`auth_db`) vs. extracting a dedicated hexagonal `audit` microservice (`audit_db`, port `8010`). Mixing `auth` session/credential data with cross-service operational events (`mt5_bridge.*`, `execution.*`) violates `<service>_db` domain isolation and forces future extraction.
2. **Logging library:** Rewriting all services with `structlog` vs. extending `trading_shared.logging` with a stdlib `JsonFormatter`, `contextvars`, and recursive secret redaction. Standard-library `logging` requires zero third-party runtime dependencies and works immediately with every service's existing `logging.getLogger(__name__)`.
3. **Level 2 production stack:** Documented now (OpenTelemetry -> SigNoz/Tempo, Sentry/GlitchTip, Grafana Loki/Alloy or Fluent Bit) with Level 1 hooks (`trace_id`, `span_id`, `stdout` JSON, `outbound_trace_headers`), while keeping local Windows development at `$0` extra infrastructure.

## Decision

1. **Dedicated `audit` microservice (`services/audit`, `audit_service`, port `8010`, `audit_db.audit_events`):**
   - Owns `audit_events` with TTL retention (`AUDIT_RETENTION_DAYS`, default `365`) and indexes on `(user_id, created_at desc)`, `(request_id)`, `(action, created_at desc)`, `(service, created_at desc)`, and unique `event_id`.
   - Exposes `POST /api/v1/audit/events` guarded fail-closed by `AUDIT_SERVICE_KEY` (`X-Service-Key` via `hmac.compare_digest`), `GET /api/v1/audit/events` (JWT-scoped to `current_user.id`, `404` on cross-tenant lookup), and `GET /api/v1/audit/admin/events` (`admin` role). No `PUT`, `PATCH`, or `DELETE` routes exist.
   - Other services emit events through a hexagonal `AuditRecorder` port (`HttpAuditRecorder` with a `1.5s` timeout and structured JSON `ERROR` log fallback so audit transport failures never block `execution.halt` or MT5 deal ingestion).
2. **Cross-cutting Level 1 observability in `libs/shared` (`trading_shared`):**
   - `context.py` (`ContextVar`s), `redaction.py` (recursive dict/list and string/traceback scrubbing), `logging.py` (`JsonFormatter` on `stdout` + `uvicorn` integration), `request_id.py` (`^[A-Za-z0-9._-]{1,64}$` validation, context binding/reset, structured `trading_shared.access` log), `errors.py` (`ErrorResponse.request_id` + `render_error`), and `http_client.py` (`outbound_trace_headers` / `create_async_client` with Level 2 W3C `traceparent` hook point).

## Consequences

- Clean `<service>_db` ownership and append-only audit guarantees across `auth`, `mt5-bridge`, `execution`, and future services (`journal-ai`, `ml-lab`, `market-intel`, `research-agents`).
- End-to-end `X-Request-ID` traceability across HTTP boundaries, `ErrorResponse` payloads, and single-line JSON `stdout` logs with automatic secret redaction.
- One additional lightweight service (`audit` on port `8010`) in `scripts/dev.ps1` and `deploy/docker-compose.yml`; Level 2 OTel/Sentry/Loki collectors can attach later without modifying business services.
