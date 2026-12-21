# Gateway caching implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Manage named memory caches in the UI, reuse safe answers or simultaneous generations, and support independent provider prompt reuse.

**Architecture:** A router owns the memory budget, cache drivers, invalidation and coordinator. Account and workspace settings persist in PostgreSQL separately from the cached answers. Shared request processing validates the actual path before replay and publishes only after delivery.

**Tech Stack:** Python 3.12+, FastAPI, SQLModel, Alembic, PostgreSQL, Next.js, React Query, Orval, Playwright.

**Spec:** [Pluggable gateway response and prompt caching](../specs/2026-12-21-gateway-caching-design.md)

## Global Constraints

- Both policies default to `opt_in`, exact reuse for 300 seconds when enabled. Allow 1–86,400 seconds. Cap the process at 256 MiB and entries at 512 KiB by default.
- Only the memory store and local coordinator ship. No credentials, additional services, remote cache or embedding calls.
- Workspace and token isolation, separate API and Playground sessions, child vetoes, fresh admission and honest accounting apply to every strategy.
- Keep pricing snapshots dynamic and Budgets discoverable. Preserve all unrelated changes. Validate using disposable PostgreSQL, mock upstreams and browser fixtures.

## Review Focus

- Renaming a cache preserves hits and shrinking it rejects oversized pending writes.
- Changed schema order misses even when outer object key order is irrelevant.
- A disconnected waiter cannot cancel a live owner. A cancelled owner cannot trigger paid retries after dispatch.
- Late feedback on an old trace cannot delete a refreshed answer.
- A deleted Playground turn or failed final send cannot leave a stored answer.
- The cache table lists metadata only. The workspace owner can view a retained answer on demand without changing hits, recency or expiry.

---

### Task 1: Storage, policy and coordination

**Files:** Create `backend/runtime/caching/{__init__,policy,store,coordinator}.py`, modify `backend/runtime/settings.py`, test `backend/tests/test_cache_store.py`.

**Interfaces:** `CachePolicy` on `Alias.cache`, `CacheSettings` with built-in limits, `resolve(...)` returning effective policy. `ResponseStore`, `MemoryStore`, `MatchStrategy`, `EmbeddingProvider`, `VectorIndex`, `InFlightCoordinator`, `LocalCoordinator` and trusted driver factories.

- [x] Test `test_cache_policy` for built-in, account, workspace, mode and path inheritance, `test_cache_store_contract` for conditional publish, read, expiry and purge against memory and a serializing substitute, and `test_cache_coordinator` for ownership and cancellation.
- [x] Run `backend/.venv/bin/pytest backend/tests/test_cache_store.py -q` and verify missing interfaces.
- [x] Implement typed contracts, limits, byte accounting, expiration, generation checks, scoped invalidation, trace references, owner and follower limits and bounded in-flight buffers.
- [x] Rerun the tests, check generation replacement, shared budget and fake vector isolation, and checkpoint the verified files.

### Task 2: Persistent configuration and management

**Files:** Create `backend/runtime/caching/{api,config}.py`, `backend/runtime/migrations/versions/034_caching.py` and `backend/tests/test_cache_admin.py`. Modify `database.py`, `service.py`, `workspace.py`, `accounts.py` and `gateway.py` under `backend/runtime`.

**Interfaces:** `/api/account/caching` and `/api/workspace/caching` return versioned settings, capabilities and limits. Workspace connections support save, test, clear and delete. `Router.cache` supplies the service to requests and management.

- [x] Exercise a blank workspace, an explicit custom connection, foreign and stale identifiers, in-use deletion, capacity changes and account-wide disable in `test_cache_admin.py`.
- [x] Run `UV_NO_SYNC=1 bash scripts/test-postgres.sh -q -k cache_admin` to confirm missing endpoints.
- [x] Persist settings separately from routing revisions. Validate references under workspace locks. Implement real disposable probe, revision conflicts, cleanup and router lifecycle.
- [x] Rerun the isolated tests and verify persistence across routers and empty caches after restart. Checkpoint.

### Task 3: Exact reuse, delivery and admission

**Files:** Create `backend/runtime/caching/{keys,delivery,runtime}.py` and `backend/tests/test_response_cache.py`. Integrate `completions.py`, `routing.py`, `execution.py`, `service.py`, `chat_output.py`, `token_policy.py`, `journal.py`, `playground.py`, `playground_store.py`, `analytics.py`, `monitoring.py` and `aggregates.py`.

**Interfaces:** Read validated request options before fields are consumed. Call `lookup` after policy resolution and before dispatch, `admit_replay` for zero-cost replays, and finish a pending fill after accounting and outer ASGI delivery. Use the response headers specified in the design.

- [x] Write JSON and stream tests with counting providers, two callers, different keys, reordered schemas, stale pins, failure and purge races. Assert one paid call plus distinct traces, zero usage and no false quality measurements. Test refresh, late rejection, partial streams, lost delivery and Playground retries.
- [x] Confirm failures with `UV_NO_SYNC=1 bash scripts/test-postgres.sh -q -k response_cache`.
- [x] Implement exact identity, path checks, replay reservation and settlement. Rebuild envelopes and capture bounded, normalized frames, keeping traces private. Add per-caller admission checks, follower wakeup and no automatic retry after uncertain dispatch.
- [x] Implement post-commit invalidations, accounting, reporting and Playground outer delivery. Rerun lifecycle, existing alias, cost and streaming tests. Checkpoint.

### Task 4: Provider prompt reuse

**Files:** Create `backend/runtime/caching/prompt.py`, `backend/tests/test_prompt_cache.py`. Integrate `completions.py`, `upstream.py` and `costs/pricing.py` where quotes and reported usage are captured.

**Interfaces:** `PromptCacheAdapter` produces per-attempt headers and payload. Apply to verified supported destinations only before pricing and reservation.

- [x] Assert stable prefix or session identifiers across different pages, token isolation, explicit bypass, custom host exclusion, fallback isolation and priced Claude writes.
- [x] Confirm missing hints with `UV_NO_SYNC=1 bash scripts/test-postgres.sh -q -k prompt_cache`.
- [x] Implement independent prompt policy and adapters. Disable upstream exact reuse on official OpenRouter, recheck capability and write prices per target.
- [x] Rerun tests including pricing and policy and checkpoint.

### Task 5: Account, workspace and alias UI

**Files:** Create `frontend/src/components/caching/`, `frontend/src/app/account/caching/page.tsx`, `frontend/src/app/caching/` and `backend/tests/caching_browser.py`. Update `backend/runtime/web.py`, `frontend/src/lib/navigation.ts`, workspace context, alias editor, Playground retry transport and generated browser contracts.

**Interfaces:** Use the generated caching operations, existing scoped links, confirmation dialog, table, select and form controls. Use the typed Playground bypass flag.

- [x] Test navigation, connection lifecycle, test cache, changing defaults, alias assignment and mobile fit with the actual static export.
- [x] Verify missing pages. Export `backend/runtime/export_openapi.py` and run `npm --prefix frontend run generate`.
- [x] Implement the approved controls and metrics using server capabilities and statuses. Preserve draft data after conflicts and validate settings in the browser and server.
- [x] Run frontend build, typecheck, workspace flows and `UV_NO_SYNC=1 bash scripts/test-postgres.sh --browser -q`. Verify the generated contract is reproducible. Checkpoint.

### Task 6: Caching reference and end-to-end checks

**Files:** `README.md`, `docs/api-v1.md` and cache tests. Configure policies through the UI and verify the existing deployment renders unchanged.

- [x] Incorporate the requested Local default and deletion controls, saved-turn replay and UI-only settings. Remove the extra test hint.
- [x] Implement and verify a structured response table and separate, owner-only answer retrieval for JSON and SSE entries.
- [x] Document setup, headers, isolation, memory bounds, metrics, limits, API and storage extensions. Include a warm versus cold provider count and latency test.
- [x] Run Ruff check and format check, registry checks, all PostgreSQL and browser tests, client generation, build, typecheck, workspace checks and deployment rendering.
- [x] Review the complete diff against the spec, fix regressions, repeat affected checks and report verified scope and limitations. Leave deployment and publishing untouched.
