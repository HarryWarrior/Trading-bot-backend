# Audit service (`services/audit`)

Append-only transversal user activity and security audit trail (`audit_db.audit_events`, port `8010`).

## Environment variables

- `ENVIRONMENT` (`local` | `test` | `prod`)
- `LOG_LEVEL` (default `INFO`)
- `JWT_SECRET_KEY` (required, >= 32 chars, shared with `auth`)
- `AUDIT_SERVICE_KEY` (required, >= 32 chars, guards `POST /api/v1/audit/events` via `X-Service-Key`)
- `MONGO_URL` / `MONGODB_URL` (default `mongodb://localhost:27017`)
- `MONGO_DB` / `DATABASE_NAME` (default `audit_db`)
- `AUDIT_RETENTION_DAYS` (default `365`, TTL on `created_at`)
- `CORS_ORIGINS`

## Endpoints

| Method | Path | Auth | Notes |
|---|---|---|---|
| `POST` | `/api/v1/audit/events` | `X-Service-Key` | Internal append-only event ingest (`201`) |
| `GET` | `/api/v1/audit/events` | JWT (`CurrentUser`) | Paginated timeline strictly scoped to `current_user.id` |
| `GET` | `/api/v1/audit/events/{event_id}` | JWT (`CurrentUser`) | Single event (`404` if missing or owned by another user) |
| `GET` | `/api/v1/audit/admin/events` | JWT (`admin` role) | Admin query with `user_id`, `request_id`, `action`, `service`, `outcome`, `from`, `to` |
| `GET` | `/health` | Public | Liveness |

No `PUT`, `PATCH`, or `DELETE` routes exist.

## Run & test

```bash
pip install -e "libs/shared[dev]" -e "services/audit[dev]"
pytest services/audit/tests -v
uvicorn audit_service.main:app --reload --port 8010
```
