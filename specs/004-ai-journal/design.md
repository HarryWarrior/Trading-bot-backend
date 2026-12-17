# 004 — AI-filled journal via MCP / API (design)

- **Status:** draft
- **Date:** 2026-11-23 (updated 2026-11-25 with MCP/AI journal research and codebase architecture)
- **Repos:** backend (this doc) · frontend counterpart: `trading-bot-frontend/specs/004-ai-journal-ui/design.md`
- **Services touched:** new `journal-ai` (port `8009`, stateless MCP server + API); `journal` (port `8002`, `JournalEntry`, `LessonSettlement`, `executionHash` deal guard, stable key preservation); `analytics` (port `8003`, deterministic behavioral leak & `ShadowAccount` PnL attribution endpoints); `auth` (port `8001`, scoped `ApiToken` management + internal verification)
- **Depends on:** 001 (`auth`, `journal`, `analytics`), 002 (`mt5-bridge` auto-synced executions), 003 (`strategies`/`execution` trade context)

## 1. Intent

Filling a trading journal by hand does not happen. Executions arrive automatically from MT5 (`002` / `003`) and report imports (`001`); this spec lets an AI agent (Claude, ChatGPT, Antigravity, or a custom HTTP client) read a trader's executions and deterministic behavioral diagnostics, then write structured journal entries — setups, reasons, emotions, mistakes, lessons, links — through a secure, auditable MCP server and REST API without hallucinating numbers, overwriting human notes, or exposing prompt-injection or order-execution paths.

## 2. Goals, non-goals, anti-goals

**Goals**
- **Journal entries (`journal`):** entries linked to trades (`trade_ids` + stable `stable_trade_keys`) and/or trading days (`entry_date`), storing `title`, `body`, tags (`setup_tags`, `mistake_tags`, `emotion_tags`, `behavioral_tags`), `rating` (`1..5`), `attachments` (links in v1), `source` (`human` or `ai:<client>`), review `status` (`suggested | accepted | edited | rejected`), `grounding_refs`, and `revision_history`.
- **Non-destructive sync preservation:** `journal_entries` lives in its own collection referencing stable natural keys (`{account_ref}|{position_id}` or `{account_ref}|{row_hash}` plus preserved `trade_id`), and `MongoDealRepository` enforces deterministic `executionHash` dedupe so re-syncing deals or re-importing reports never drops or overwrites human or accepted AI notes.
- **Deterministic behavioral leak & attribution layer (`analytics`):** compute objective behavioral metrics in pure Python (`Decimal`) *before* any LLM reflects: `revenge_trading` clusters, `overtrading` sessions, `post_loss_sizing_anomaly`, `session_drift`, and `ShadowAccount`-style missed/noise PnL attribution.
- **MCP server (`journal-ai`):** `FastMCP` (`modelcontextprotocol/python-sdk`) exposing Streamable HTTP (`/api/v1/journal-ai/mcp`) + local `stdio` dev mode, with scoped tools (`journal_status`, `list_accounts`, `list_trades`, `get_trade`, `list_journal_entries`, `get_stats`, `detect_behavioral_leaks`, `list_lessons`, `annotate_trade`, `create_journal_entry`, `record_lesson`, `settle_due_lessons`, `start_daily_review`, `get_review_status`) strictly isolated to the authenticated token owner.
- **Personal API tokens (`auth`):** revocable tokens (32+ random bytes, shown once, SHA-256 hashed, scoped `journal:read`, `journal:write`, `analytics:read`, with `last_used_at` and optional `expires_at`) usable on both MCP Streamable HTTP and REST `/api/v1/journal-ai/*`.
- **Numeric grounding & ex-post lesson settlement:** AI-written entries citing performance numbers must pass deterministic `audit_narrative_numeric_grounding` against `EvidenceStore` references from `analytics`/`journal`; AI lessons/hypotheses are timestamped and later scored (`settled`) against subsequent trade outcomes.

**Non-goals** — in-app conversational LLM chat UI (deferred), live/paper order-placement tools on the journal MCP server, financial advice or trade signals, binary screenshot object storage unless requested in open questions.

**Anti-goals** — AI overwriting or deleting human-written notes (including during deal/report rebuilds); cross-tenant leakage of trades, entries, or tokens; registering any broker order-execution tool inside `journal-ai`; unguarded stored prompt injection from imported MT5 deal comments or notes; hallucinated PnL/win-rate figures persisted into journal entries; silent multi-currency summation or silent fallback across accounts when an invalid `account_ref` is supplied.

## 3. Constraints

- **Tokens & auth (`.agents/rules/security.md`):** `ApiToken` follows the `mt5-bridge` `IngestToken` standard (`secrets.token_urlsafe(32)`, shown once on creation, SHA-256 hex digest in `auth_db.api_tokens`, scoped, revocable, `last_used_at`). Return `404` (never `403`) on cross-user resource IDs.
- **Zero broker execution surface (`ibkr-mcp` / `daily_stock_analysis` pattern):** `journal-ai` must never import `execution`, `mt5`, or `mt5-bridge` command placement clients/tools. Every MCP tool declares explicit hints (`readOnlyHint`, `destructiveHint`, `openWorldHint`), defaulting to read-only.
- **Prompt-injection & DNS-rebinding defense (`alpaca-mcp-server` + `daily_stock_analysis` pattern):**
  - `HostOriginGuardMiddleware` enforces strict `Host` (`421`) and `Origin` (`403`) checks on Streamable HTTP `/mcp`.
  - `TrustBoundaryMiddleware` tags outputs (`api_structured` for numeric facts vs `external_text` with explicit untrusted-data framing for deal comments, user notes, and attachment titles).
  - Secret redaction scrubs bearer tokens, `X-Service-Key`, and JWTs from all tool responses and `stderr` logs (`stdout` remains untouched for `stdio` JSON-RPC framing).
- **Strict request context (`LuxAlgo/trade-journal` `ai-scope` + `ibkr-mcp` pattern):** Pydantic input schemas use `extra="forbid"` and `@model_validator` rejecting mutually exclusive temporal parameters (`date_from`/`date_to` vs `lookback_days`) or unknown `account_ref`. Multi-currency/multi-account rollups explicitly separate totals or require explicit `account_ref` / `all_accounts=True`.
- **Deterministic numeric grounding (`FinRobot` + `TradingAgents` pattern):** `EvidenceStore` assigns session/request IDs `e1..eN` to `journal` and `analytics` outputs. Before persisting an AI entry that includes numeric claims or `grounding_refs`, `audit_narrative_numeric_grounding` verifies claimed PnL, win rate, trade count, and profit factor against the cited evidence within rounding tolerance (`0.01` USD / `0.1%`).
- **Hexagonal & platform rules:** `adapters → application → domain`, `trading_shared.envelope` (`ok`, `Page`, `AppError`), `test_architecture.py`, `test_no_fake_data_guard.py`, English-only identifiers/API messages, SaaS-safe licenses only (`virattt/dexter` has no `LICENSE` file on disk — clean-room patterns only, zero copied code).

## 4. Research

Full evaluation log: [`docs/integrations/README.md`](../../docs/integrations/README.md) and sibling teardowns in `../trading-ai-lab/docs/repos/`.

| Candidate | License | Purpose / Key Pattern | Verdict |
|---|---|---|---|
| `modelcontextprotocol/python-sdk` (`FastMCP`) | MIT | Official Python MCP SDK (Streamable HTTP + `stdio` + tool annotations) | **Adopted** |
| `alpacahq/alpaca-mcp-server` | MIT | `TrustBoundaryMiddleware`, `HostOriginGuardMiddleware`, OpenAPI allowlist + curated overrides | **Reference** (adapt security middlewares) |
| `christospappas/ibkr-mcp` | MIT / ISC | Read-only default hints, strict temporal validation (`.strict()` + `.refine()`), dual `content` + `structuredContent` | **Reference** |
| `LuxAlgo/trade-journal` | MIT + `TRADEMARKS.md` | Stable `RoundTrip` key preserving notes, `executionHash` dedupe, strict `ai-scope` context | **Reference** (domain/idempotency rules) |
| `ZhuLinsen/daily_stock_analysis` | MIT + Apache-2.0 | `McpReadOnlySurface`, output secret redaction, `stderr` logging, 4-step async job tools (`start_*` / `get_status`) | **Reference** |
| `AI4Finance-Foundation/FinRobot` V2 · `TauricResearch/TradingAgents` | Apache-2.0 | `audit_narrative_numeric_grounding`, `EvidenceStore` (`e1..eN`), ex-post lesson `settlement` | **Reference** |
| `HKUDS/Vibe-Trading` | MIT + `NOTICE` | `ShadowAccount` deterministic trade-journal PnL attribution, `_HostGuardMiddleware` | **Reference** |
| `virattt/dexter` | None on disk | 3-tier context compaction, `memory_flush`, `partitionToolCalls`, rubric contradiction veto | **Clean-room reference only** (do not copy code) |

## 5. Approaches

1. **Chosen — Dedicated stateless `journal-ai` service (`port 8009`) + domain extensions in `auth`, `journal`, and `analytics`:**
   - `auth` owns `ApiToken` lifecycle and internal verification (`auth_db`).
   - `journal` owns `JournalEntry` and `LessonSettlement` persistence (`journal_db`) so human notes, AI annotations, and trades live under one transactional/ownership boundary without breaking `trades` re-syncs.
   - `analytics` owns deterministic behavioral leak detection and `ShadowAccount` attribution (`analytics` stateless compute over `journal`).
   - `journal-ai` owns the MCP protocol surface (`FastMCP` Streamable HTTP + `stdio`), public token-authenticated REST API, `TrustBoundaryMiddleware`, `HostOriginGuardMiddleware`, `EvidenceStore` + numeric grounding validator, and async review jobs.
   - *Trade-off:* Adds one lightweight stateless container/process (`journal-ai`), but isolates MCP protocol/prompt-injection/DNS-rebinding defenses cleanly from core `journal` and `analytics`.
2. **Alternative — Embed MCP endpoints directly inside `journal`:**
   - *Rejected:* Mixes MCP protocol transport, token scope middleware, and LLM security guards into the core execution ingestion service, violating single responsibility and widening the blast radius of external AI clients.

## 6. Design

- **`auth` (`port 8001`, `auth_db`):**
  - Domain: `ApiToken` (`id`, `user_id`, `name`, `token_prefix`, `hash`, `scopes: tuple[ApiScope, ...]`, `created_at`, `last_used_at`, `revoked_at`, `expires_at`), `ApiScope` (`journal:read`, `journal:write`, `analytics:read`).
  - Endpoints:
    - User JWT: `POST /api/v1/auth/api-tokens` (returns `ApiTokenOut` + one-time `plaintext_token`), `GET /api/v1/auth/api-tokens` (paginated), `DELETE /api/v1/auth/api-tokens/{token_id}` (revoke).
    - Internal `X-Service-Key`: `POST /api/v1/auth/internal/api-tokens/verify` (`{"token": "..."}` -> `user_id`, `token_id`, `scopes`, `expires_at`; updates `last_used_at`).

- **`journal` (`port 8002`, `journal_db`):**
  - Domain extensions:
    - `RawDeal` / `MongoDealRepository`: add deterministic `execution_hash` (SHA-256 over canonical `user_id|account_ref|ticket|position_id|time|type|entry|symbol|volume|price`) stored on raw deals + verified on ingest.
    - `JournalEntry`: `id`, `user_id`, `account_ref`, `entry_date` (`date | None`), `trade_ids: list[str]`, `stable_trade_keys: list[str]`, `title`, `body`, `setup_tags: list[str]`, `mistake_tags: list[str]`, `emotion_tags: list[str]`, `behavioral_tags: list[str]`, `rating: int | None` (`1..5`), `attachments: list[Attachment]`, `source` (`"human"` or `"ai:<client>"`), `status` (`"suggested" | "accepted" | "edited" | "rejected"`), `grounding_refs: list[GroundingRef]`, `revision_history: list[EntryRevision]`, `created_by`, `created_at`, `updated_at`.
    - Invariant: updating/re-upserting trades never touches `journal_entries`; AI writes cannot overwrite an entry whose `source == "human"` or `status == "edited"` unless explicit `create_journal_entry` creates a separate AI entry or updates an existing `ai:*` `suggested` draft.
    - `LessonSettlement`: `id`, `user_id`, `account_ref`, `journal_entry_id`, `hypothesis`, `target_metric` (`win_rate | net_profit | profit_factor | revenge_count`), `observation_trades: int` (default `10`), `baseline_value: Decimal`, `baseline_at: datetime`, `status` (`"pending" | "settled"`), `settled_value: Decimal | None`, `delta: Decimal | None`, `verdict` (`"improved" | "regressed" | "neutral" | None`), `settled_at: datetime | None`.
  - Endpoints:
    - User JWT: `GET/POST /api/v1/journal/entries`, `GET/PATCH/DELETE /api/v1/journal/entries/{id}`, `POST /api/v1/journal/entries/{id}/accept`, `POST /api/v1/journal/entries/{id}/reject`, `POST /api/v1/journal/entries/{id}/revert`, `GET/POST /api/v1/journal/lessons`, `POST /api/v1/journal/lessons/settle`.
    - Internal `X-Service-Key` (for `journal-ai` acting on behalf of verified token/JWT `user_id`): `/api/v1/journal/internal/users/{user_id}/trades`, `/trades/{trade_id}`, `/entries`, `/lessons`.

- **`analytics` (`port 8003`, stateless):**
  - Pure domain module `domain/behavioral.py`:
    - `detect_behavioral_leaks(dataset, *, revenge_window_minutes=15, overtrading_daily_cap=None, size_spike_ratio=Decimal("1.5")) -> BehavioralReport`
    - Computes: `revenge_trades` (loss followed within window by same/larger size or rapid re-entry), `overtrading_days` (sessions exceeding threshold), `post_loss_sizing_spikes`, `session_drift` (by UTC/session bucket), and `shadow_attribution` (`realized_net`, `noise_trades_pnl`, `revenge_pnl_impact`, `oversized_loss_impact`, `core_edge_pnl` — all `Decimal`, multi-account/currency-safe).
  - Endpoints:
    - `GET /api/v1/analytics/behavioral-leaks` (JWT, optional `account_ref`, `date_from`, `date_to`)
    - Internal `X-Service-Key` endpoints (accepting explicit `user_id` via `JournalHttpTradeSource` service-key path or forwarded token) for `journal-ai`: `/api/v1/analytics/internal/users/{user_id}/summary`, `/behavioral-leaks`.

- **`journal-ai` (`port 8009`, stateless):**
  - Adapters inbound:
    - `FastMCP` Streamable HTTP mounted at `/api/v1/journal-ai/mcp` (guarded by `HostOriginGuardMiddleware` + `ApiToken` auth) and CLI `stdio` entrypoint (`python -m journal_ai_service.mcp_stdio`).
    - FastAPI REST router `/api/v1/journal-ai`:
      - `GET /health`, `GET /mcp/config-snippet` (returns copyable Streamable HTTP & stdio configs)
      - `GET /trades`, `GET /trades/{id}`, `GET /stats`, `GET /behavioral-leaks` (token or JWT read)
      - `POST /entries`, `POST /trades/{id}/annotate` (token or JWT write, runs `audit_narrative_numeric_grounding`)
      - `POST /reviews/start`, `GET /reviews/{job_id}`, `GET /reviews/latest` (4-step async deterministic + AI-ready review bundle)
  - Core application services:
    - `EvidenceStore` (`e1..eN` per session/request with `resolve_ref`) + `audit_narrative_numeric_grounding` (checks numeric claims against `EvidenceStore` snapshots).
    - `TrustBoundaryMiddleware` + secret redaction + `ai-scope` strict filter validator.

## 7. Open questions

1. **AI client onboarding & auth in v1:** Start with **personal Bearer API tokens** (`Authorization: Bearer <token>`) on Streamable HTTP (`/api/v1/journal-ai/mcp`) + local `stdio` bridge (works immediately with Claude Code/Desktop, Antigravity, Cursor, and custom scripts), and defer full OAuth 2.1 Dynamic Client Registration (for ChatGPT remote connectors) to a follow-up — or do we need OAuth 2.1 in v1?
2. **Screenshots / attachments in v1:** Store validated external URLs/chart links only (`https://...`) in v1 (recommended to avoid object-storage/S3 dependency), or also support local/S3 image uploads?
3. **Default status of AI-written journal entries:** Should AI-written entries default to `status="suggested"` requiring a 1-click user **Accept / Edit / Reject** in Nuxt 3 (recommended for safety and auditability), or apply immediately as `accepted` with an `ai:<client>` badge and revert history?

## 8. Done when

1. A user creates a scoped personal API token (`journal:read`, `journal:write`, `analytics:read`) in `auth` (shown once, stored as SHA-256 hash) and revokes it cleanly.
2. From an authenticated MCP client (Streamable HTTP + `HostOriginGuardMiddleware` or `stdio`) and via REST `/api/v1/journal-ai`, an agent queries trades (`list_trades` with strict Pydantic `extra="forbid"` scope) and deterministic behavioral-leak / `ShadowAccount` stats (`detect_behavioral_leaks`), receives `TrustBoundaryMiddleware`-tagged outputs with zero secrets leaked and zero order-execution tools registered.
3. The agent writes a grounded `ai:<client>` journal entry (`annotate_trade` / `create_journal_entry`), passes `audit_narrative_numeric_grounding` (fabricated PnL/win-rate claims fail with `GROUNDING_MISMATCH`), records/settles an ex-post lesson, and re-syncing deals or re-importing reports never overwrites human notes or accepted AI entries.
4. Multi-tenant isolation (`404`/empty on cross-user access), `test_architecture.py`, `test_no_fake_data_guard.py`, Ruff, and cross-service acceptance tests (`tests/acceptance_services/test_ai_journal_flow.py`) all pass with 0 skipped tests.
