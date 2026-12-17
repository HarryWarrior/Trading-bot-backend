# 011 — Contextual Help, Glossary & Interactive Tutorials Implementation Plan

**Goal:** Lock and document the backend architectural boundary for v1 contextual help—confirming zero backend service, endpoint, or database changes while preserving an optional `auth` preferences contract for v1.1.
**Architecture:** In v1, all glossary entries, tooltips, and interactive walkthrough tours live exclusively in the frontend (`trading-bot-frontend/features/help/` + `AppHelpTooltip.vue`) with browser `localStorage` persistence. No `help`/`cms` microservice or `auth_db` schema change is introduced in v1.
**Spec:** `specs/011-contextual-help-and-tutorials/design.md`

## Global constraints

- **Locked Decision 1 (v1 tour persistence scope):** Browser `localStorage` only in v1; zero backend service, endpoint, or database changes.
- **No `help` / `cms` microservice:** Static EN/ES UI copy stays in the frontend; no unescaped HTML/Markdown served from backend endpoints.
- **Future v1.1 boundary (deferred):** If cross-device sync is later approved, preferences belong on `auth` (`auth_db.users`, `GET/PATCH /api/v1/auth/me/preferences`) wrapped in `trading_shared` `ok(...)` envelope, scoped strictly by JWT `user_id`, with server-side enum/slug validation for `completed_tours: list[Literal["strategies", "mt5", "analytics", "journal"]]` and `help_hints_enabled: bool = True`.
- **Non-blocking:** `/strategies`, `/mt5`, `/analytics`, and `/journal` workflows never depend on or block on any help-preference endpoint.

## Review focus

- Confirm zero backend runtime/service/DB diffs in v1 (`Trading-bot-backend` changes for Spec 011 are documentation-only).
- Confirm `docs/CHANGELOG.md` under `## [Unreleased]` reflects the locked Spec 011 boundary so `test_changelog_guard.py` remains green.

---

### Task 1: Backend boundary confirmation & spec hygiene

**Files:**
- Modify: `specs/011-contextual-help-and-tutorials/design.md` (`Status: approved`)
- Modify: `specs/README.md` (row `011` -> `in-progress`, link `plan.md`)
- Create: `specs/011-contextual-help-and-tutorials/plan.md`
- Modify: `docs/CHANGELOG.md`

**Interfaces:**
- Consumes: Locked Decision 1 from `specs/011-contextual-help-and-tutorials/design.md`.
- Produces: Approved boundary documentation for `trading-bot-frontend` Spec 011 (`011-contextual-help-ui`) and deferred v1.1 `auth` preference contract (`GET/PATCH /api/v1/auth/me/preferences`).

- [x] **Step 1:** Set `Status: approved` in `specs/011-contextual-help-and-tutorials/design.md` and `in-progress` in `specs/README.md`.
- [x] **Step 2:** Create `specs/011-contextual-help-and-tutorials/plan.md` recording locked Decision 1 and deferred v1.1 `auth` contract.
- [x] **Step 3:** Add concise Spec 011 boundary/decision entry under `## [Unreleased]` in `docs/CHANGELOG.md`.
- [x] **Step 4:** Verify `frontend` Spec `011-contextual-help-ui` ships without any backend service dependency, then transition Spec 011 to `done`.

## Rulings

- `Task 1: Locked Decision 1 confirmed — zero backend code, route, or MongoDB collection changes in v1; cross-device auth preferences deferred to v1.1.`
