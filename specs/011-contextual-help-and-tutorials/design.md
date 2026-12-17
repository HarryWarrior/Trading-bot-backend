# 011 — Contextual Help, Glossary & Interactive Tutorials (design)

- **Status:** draft
- **Date:** 2026-12-17
- **Repos:** backend (boundary doc) · frontend counterpart: `trading-bot-frontend/specs/011-contextual-help-ui/design.md`
- **Services touched:** none in v1 (frontend-first static registry); optional future `auth` user-preferences extension
- **Depends on:** none (referenced by [010](../010-backtest-rigor-and-trade-inspector/design.md), [012](../012-history-strategy-draft-and-replay/design.md))

## 1. Intent

Traders face domain-heavy parameters across `/strategies`, `/mt5`, `/analytics`, and `/journal` (e.g., `SQN`, `Expectancy (R)`, `embargo_bars`, `max_spread_to_sl_ratio`, MT5 EA `Allow WebRequest` & ingest tokens, behavioral leak flags). This spec establishes the architectural boundary: v1 delivers contextual tooltips, bilingual EN/ES glossary entries, and step-by-step tutorials entirely in the frontend without introducing a backend CMS microservice.

## 2. Goals, non-goals, anti-goals

**Goals**
- Explicitly confirm **no new backend service or database collection** is created for contextual help in v1 (KISS/YAGNI).
- Define an optional, backwards-compatible `auth` preference contract (`dismissed_tours`, `help_hints_enabled`) in case cross-device tour-dismissal sync is approved in v1.1.

**Non-goals**
- Building a `help` / `cms` microservice or admin rich-text editor.
- Serving unescaped user-generated HTML/Markdown from backend endpoints.
- LLM-powered live support chat inside the help widget.

**Anti-goals**
- Blocking `/strategies`, `/mt5`, `/analytics`, or `/journal` workflows if any help-preference endpoint is unavailable.
- Creating backend maintenance overhead for static UI field copy that evolves with frontend releases.

## 3. Constraints

- **Service boundaries (`.agents/rules/architecture.md`):** If cross-device tour state is ever persisted, it belongs on `auth` (`auth_db.users` or `auth_db.user_preferences`) scoped strictly by JWT `user_id`, never in a separate microservice.
- **Security (`.agents/rules/security.md`):** Tour identifiers are validated against a strict server-side enum/slug whitelist if persisted.
- **English-only docs/contracts:** Backend preference keys and error codes remain English `snake_case` / `UPPER_SNAKE_CASE`.

## 4. Research

Not applicable — no external backend libraries or services required.

## 5. Approaches

1. **Frontend-first static typed EN/ES registry + `localStorage` tour state in v1 (Chosen):**
   - *Pros:* Zero backend latency, zero deployment footprint, type-checked against frontend field keys, works on every route including unauthenticated screens if needed.
   - *Cons:* Clearing browser storage resets dismissed tour state.
2. **Optional `auth` preference sync (`PATCH /api/v1/auth/me/preferences`) in v1.1:**
   - *Pros:* Remembers completed tours across devices.
   - *Cons:* Minor `auth` schema/endpoint addition; deferred unless owner requests cross-device sync now.
3. **Dedicated `help-cms` backend service:**
   - *Rejected:* Violates YAGNI for static glossary and tour copy tightly coupled to UI controls.

## 6. Design (Optional `auth` Extension Contract — Deferred Unless Approved)

If the owner approves cross-device tour persistence:
- `auth` adds `UserPreferences` (`help_hints_enabled: bool = True`, `completed_tours: list[Literal["strategies", "mt5", "analytics", "journal"]]`) on `auth_db.users`.
- `GET /api/v1/auth/me/preferences` and `PATCH /api/v1/auth/me/preferences` wrapped in `trading_shared` `ok(...)` envelope, scoped by JWT `sub` (`user_id`).

## 7. Decisions (recommended defaults locked 2026-12-17)

1. **Tour persistence scope (v1):** Browser `localStorage` only in v1 (zero `auth` service changes required; cross-device `GET/PATCH /api/v1/auth/me/preferences` remains deferred until a user settings page is introduced).

## 8. Done when

1. Frontend Spec [011](../../../trading-bot-frontend/specs/011-contextual-help-ui/design.md) ships reusable `AppHelpTooltip.vue` and `features/help/` with zero unnecessary backend service sprawl.
