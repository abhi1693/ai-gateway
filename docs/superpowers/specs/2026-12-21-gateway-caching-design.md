# Gateway response and prompt caching

Proposed for review · 21 December 2026

## Behaviour

An application can opt a summarizer into two independent optimizations. **Exact response caching** lets the gateway reuse a completed answer. **Provider prompt caching** lets a provider reuse work on a stable prefix while generating a new answer. Concurrent requests can share one generation when exact caching is enabled.

| Request under the same token and policy | Gateway result | New inference |
| --- | --- | --- |
| First summary of page A | `MISS` | One normal generation |
| Same page A while the first request is running | `COALESCED` after the first succeeds | None for the waiting caller |
| Same page A within the lifetime of the entry | `HIT` | None |
| Same instructions, different page B | `MISS` | Fresh answer, possibly with a provider prefix hit |
| Same page A after a schema change, expiry or token rotation | `MISS` | Fresh answer |
| Caller requests fresh output | `BYPASS` | Fresh answer, no local read or write |

Each row assumes an authorized, eligible text request on one router process. The gateway can still retry or fail over within a single live execution. An exact match can repeat a randomized answer. Use bypass when variety matters.

## Approaches

* **Two independent layers with in-flight deduplication** is the selected direction. It covers both page retries and fresh pages with shared instructions. It needs explicit rules for isolation, accounting and cancellation.
* **Exact caching alone** simplifies delivery but saves no prefix work across different pages. The [OpenRouter response cache](https://openrouter.ai/docs/guides/features/response-caching) documents per-key isolation, streaming replay, and independent billing of concurrent misses. Build the cache locally to isolate gateway tokens sharing one provider account. Do not enable a second upstream response cache.
* **Semantic matching** can increase reuse for paraphrases. Similar pages can differ in one price, date or conclusion. Defer embeddings, similarity thresholds and vector storage. [GoModel](https://gomodel.enterpilot.io/docs/features/cache) offers a useful precedent for independent matching strategies, provider-specific hints and coalescing.

The following defaults and implementation choices are proposals. They make no assumption about OpenRouter's internal storage.

## Controls and inheritance

Configure each layer independently. Keep the existing intent classification cache and its TTL separate.

| Scope | Settings | Default |
| --- | --- | --- |
| Gateway operator | `RESPONSE_CACHE_POLICY`, `PROMPT_CACHE_POLICY` each accept `off`, `opt_in`, `on` | Both `opt_in` |
| Gateway response defaults | `RESPONSE_CACHE_TTL_SECONDS`, `RESPONSE_CACHE_MAX_BYTES`, `RESPONSE_CACHE_MAX_ENTRY_BYTES` | 300 seconds, 256 MiB per router process, 512 KiB per entry |
| Workspace | Each layer accepts `inherit`, `off`, `opt_in`, `on`. Optional default TTL | Inherit |
| Entry alias | Each layer accepts `inherit`, `off`, `on`. Optional response TTL and matching mode | Inherit, `exact` |
| Nested alias | Inherit, veto a layer or shorten the response lifetime on that path | Inherit |

An operator or workspace `off` is absolute for its layer. Otherwise the workspace sets the default. Under `opt_in` only an explicitly enabled entry alias participates. Under `on` eligible aliases and direct models participate unless disabled. A child cannot enable a disabled parent. Apply the shortest explicit child TTL on the chosen path. Sibling branches are independent. Operator and workspace TTLs are defaults that the entry alias can replace. Accept integer lifetimes of 1–86,400 seconds. Never extend expiry on reads.

For example, with the gateway set to `opt_in`, a `summarize` alias can enable exact responses for an hour and leave the rest of the workspace unchanged. If it routes through `private` with caching off, that branch cannot populate the cache. A path through `short` with a 90-second cap can retain the answer for at most 90 seconds. Setting the global response policy to `off` stops reuse on both paths while preserving the saved settings.

For example, the summarizer's alias would include this policy in its API representation and export.

```json
{
  "cache": {
    "response": { "policy": "on", "mode": "exact", "ttl_seconds": 3600 },
    "prompt": { "policy": "on" }
  }
}
```

Keep the matching strategy independent of the storage backend. A future response strategy supplies its own validated configuration, lookup and write logic. All strategies share the same eligibility, isolation, delivery and accounting rules. Reject unknown modes. Deduplicate only identical requests even if a future strategy allows approximate matches.

Expose workspace defaults and usage from **Aliases → Caching**. Show both effective settings and the source of inherited values under **Edit alias → Responses**. Show “Varies by target” for mixed paths, with each path's restrictions available. A global disable explains why enabling an alias has no effect. Use revision-checked workspace edits, saved alias versions, the generated API client and existing workspace authorization. Missing fields preserve current behaviour.

### Request contract

* `X-AI-Cache: bypass` retains today's classifier bypass. It also skips response reads, writes and waiting. Honour request `Cache-Control: no-store` and `no-cache` as response-cache bypasses. Keep response `Cache-Control: no-store` for clients and intermediaries.
* `X-AI-Cache-TTL: 60` can shorten an enabled lifetime. Reject duplicate, malformed or out-of-range values with HTTP 400. A longer TTL cannot extend policy. Requests cannot override a disabled layer. Keep these headers inside the gateway.
* `X-AI-Prompt-Cache: bypass` suppresses gateway-added prompt hints independently. Bypassing response reuse alone still allows prefix reuse on a fresh generation. Suppressing hints cannot guarantee that a provider disables its own automatic caching.
* Return `X-AI-Cache-Status` as `MISS`, `HIT`, `COALESCED` or `BYPASS` on successful chat responses. For a replay include `X-AI-Cache-Age` and remaining `X-AI-Cache-TTL` in seconds. A miss means a lookup found no usable entry. An eventual write can still be skipped.
* Playground **Regenerate** and **Retry** must generate a fresh answer. Carry an explicit `bypass_response_cache` flag in the typed Playground request and set it in the internal dispatch. Keep the existing ban on forwarding browser headers. Leave the original entry unchanged.

## Exact matches and routing

Start with live `POST /v1/chat/completions` for text and structured JSON, including streaming and Playground. Keep Playground chats and API sessions in separate partitions. Bypass response reuse for queued jobs including restarts and Batch, evaluations and benchmarks, previews, internal calls, active intent classification or model evaluation, live search, attachments, media, file output, native sockets and standalone decisions. An exact task rule that removes the classifier can qualify. The current chat contract rejects tool calls. Adding tool execution or replay is outside this change.

1. Authenticate and enforce request limits. Parse and validate the complete input. Preserve the original validated fields before task, validation, limit and delivery fields are removed. Resolve the entry alias, task rule, rollout variant and current session pin. Check grants and policy before considering reuse.
2. Build an opaque, versioned, keyed digest for lookup and joining. Include workspace, token identity and credential rotation, permissions, project, workspace and registry revisions, caller surface, endpoint, requested target, task, variant, session partition, pin, delivery mode, stream options and the validated generation request. Include the requested TTL cap and prompt-cache bypass so requests with different provider permissions cannot share a live fill. Exclude trace preference, request ID and idempotency key. Apply idempotency separately.
3. Normalize insignificant JSON formatting and ordinary envelope key order. Preserve message text byte for byte after decoding, array order, omitted versus explicit generation parameters and schema object order. [Structured output key order](https://developers.openai.com/api/docs/guides/structured-outputs) can be observable. Include all local checks and policy limits, even those stripped before dispatch.
4. Store a second digest binding the entry to the actual alias path and positions, provider account identity, protocol, concrete model, effort, effective policy and final generation inputs. Keep only the routing metadata needed to reconstruct that path. On lookup reapply the path's rules, recheck the current pin and recompute the binding. Missing or stale evidence for required checks means no replay.
5. Cache at the requested alias level. Rank and advance round-robin cursors only on live misses. A hit can reuse the previous eligible model for the TTL. It never establishes, clears or renews a fallback pin or serves as a circuit recovery probe. Never publish a fallback, retry, escalated answer, skipped primary or recovery probe. An unavailable cached path returns to normal selection.

| Check on a matching entry | Behaviour |
| --- | --- |
| Invalid credentials, revoked grants, changed revision, duplicate key, exhausted or unreported token allowance, client rate or concurrency limit | Return the normal admission error. Never fall through to a paid attempt. |
| Model removed, disabled or incompatible, path no longer allowed, mandatory quality, context, latency or reliability threshold unmet | Discard that candidate. Apply normal routing to the current request, including denial if no eligible target remains. |
| Provider busy, provider quota low, circuit open, cost quote missing, dollar budget exhausted or another token charge pending | A verified zero-cost replay remains eligible. These checks protect dispatch. Any miss must pass them before inference. Leave existing pending charges untouched. |

Keep responses only after output checks, successful accounting and complete delivery to the gateway's client transport. Reject refusals, truncation, invalid JSON or schema checks, empty content, errors, partial streams, unrequested media and oversized entries. For Playground also wait for the saved turn and the outer response write. A failure of optional cache storage leaves the live result intact. Authorization, policy and accounting failures remain authoritative.

## Concurrent requests and delivery

Use one process-wide map of pending operations keyed by the same isolated request digest. Join before provider capacity checks so an occupied provider slot does not turn the duplicate into a second dispatch or an unnecessary failover. Resolve the effective child policy before publishing. If the selected path opts out, release waiters immediately to route independently.

* The first caller owns the live execution and its ordinary provider reservations. Others wait for a completion signal. No database lock, transaction, provider slot or spending reservation is held by a waiter. Each caller keeps its own project limits, deadline, cancellation, identity, idempotency key and trace.
* After waiting, recheck authorization, revision, policy, entry binding and expiry. Admit a replay as its own request. A reused live idempotency key still yields the existing duplicate response at admission. Distinct keys may share a generation. A waiting caller disconnecting never cancels another caller.
* Wake waiters on every exit. If the first caller cancels or fails its own admission before dispatch, elect at most one waiting caller to retry admission under its own credentials and deadline. A shared validation or permission error follows the usual rejection path. No failed result is stored.
* After dispatch, never automatically retry a failed generation on behalf of waiting callers. Return the sanitized terminal error for a definitive failure such as `output_validation_failed`. For cancellation, uncertain delivery or unconfirmed settlement return HTTP 503 `cache_fill_interrupted` with `X-Should-Retry: false`. Share no original body, provider details or trace. A subsequent explicit request can try again.
* For a valid but uncacheable result such as an oversized answer, release waiters to ordinary routing within their own deadlines. Bound pending keys, followers and capture memory. At capacity skip optional caching. The one-generation guarantee applies to eligible successful fills within these limits.
* Capture an allowlisted answer or normalized SSE deltas only. A live stream forwards immediately while capturing within the size bound. Publish only after all choices finish with `stop`, accounting commits and the final `[DONE]` is sent successfully. Followers wait for completion and then receive a replay. No partial live fan-out. Maintain separate entries for streamed and JSON requests.
* Generate a fresh completion ID, timestamp, request ID and trace per caller. Rebuild visible input from the current request, honour `include_input`, and attach only that caller's routing details. Return zero prompt, completion and total usage on hits and coalesced replays. SSE includes zeroed usage only when requested. Never replay the original trace, provider headers, usage or input echo.

## Provider prompt reuse

Apply hints to live API and Playground text answer calls after choosing a concrete target. A classifier or evaluator on the alias prevents response replay but still allows hints on the main answer. Do not add hints to the classifier, evaluator, job, benchmark, preflight, search, attachment, media, file, socket or standalone decision paths. Preserve the original message order. Put reusable instructions first and the page content last in client examples. Never rewrite user text to manufacture a prefix. Build a fresh outbound copy on each attempt so a fallback cannot inherit another adapter's fields.

Use a stable opaque value scoped to the credential, workspace, policy, requested target, variant, connection, model and either the explicit `X-AI-Session`, Playground chat or leading system/developer instructions. Exclude the changing page from a shared prefix identifier. No session and no stable prefix means no derived hint. Never forward raw session IDs or credentials as hints. Use separate keyed digests for lookup, session routing and prefix grouping. Applications sharing one gateway token must supply distinct session identifiers when they need separate end-user partitions.

| Verified destination | Gateway action |
| --- | --- |
| Official OpenRouter Chat Completions | Send a scoped `x-session-id` for an explicit conversation. Otherwise use a scoped `prompt_cache_key` for stable instructions where supported. [OpenRouter sticky routing](https://openrouter.ai/docs/guides/best-practices/prompt-caching) remains best effort. Set `X-OpenRouter-Cache: false` on outbound chat requests even on bypass to prevent a preset enabling response sharing across gateway tokens. |
| Official OpenAI Chat Completions with support | Send a scoped [prompt_cache_key](https://developers.openai.com/api/docs/guides/prompt-caching). Use the model's default retention. |
| Other providers, custom URLs or unsupported protocols | Preserve the request and record provider-reported cache usage when available. |

Respect disabled session affinity for conversation hints. Existing gateway fallback affinity and weighted selection stay unchanged. OpenRouter stickiness applies within the chosen connection. A different gateway target may lose prefix reuse.

For models requiring explicit writes, offer a separate alias option `cache.prompt.allow_explicit_writes`. Only `true` on an enabled entry alias permits writes. An explicit `false` on any child vetoes them. In the first adapter, only a verified OpenRouter Claude model with supported ephemeral caching can receive a five-minute `cache_control` breakpoint on the final leading system instruction. Mark no changing page text. Require a confirmed compatible model, a stable instruction block and trusted pricing covering the possible write premium before using this option. If any is missing, omit the breakpoint and record the reason. Apply the existing worst-case quote with the augmented payload before reservation. Defer longer retention. [OpenRouter documents the write costs and supported controls](https://openrouter.ai/docs/guides/best-practices/prompt-caching#anthropic-claude).

## Accounting, storage and operations

* Add a replay admission path alongside `Meter.begin` and `journal.reserve`. Recheck the token under the existing locks, enforce duplicate protection, project and token request rates, project and nested alias concurrency, and existing blocked-token rules. Record a request and release its lease through normal settlement. Avoid creating a pending token charge, a provider call, a USD hold, a circuit observation or a model performance sample. Enforced USD limits still gate every actual dispatch.
* A replay completes with zero dispatched calls, known zero usage and zero spend. Handle this explicitly in execution summaries, traces and rollups. Keep the source model as routing metadata. Provider prompt reads and writes belong to real calls. Use reported usage and existing runtime prices. Missing pricing stays unknown. Never assume a discount for budget admission.
* Maintain a byte-bounded in-memory LRU shared by the router's workspace applications. Cap metadata, entry count and in-flight buffers as well as payload size. Use monotonic expiries, periodic expiry removal and read-time checks. Restart clears entries. No raw requests, generated answers or session IDs go into cache-related database records, logs or metrics. Answers in memory can still contain sensitive text.
* Allow workspace and alias purges. Invalidate every entry whose path contains the purged alias, including requests through parents. Invalidate pending writes from before the purge so a concurrent old response cannot restore purged content. Keep live state and purges explicitly process-local. Multiple routers can independently miss. A future shared store such as Valkey or Redis also needs distributed coordination and invalidation to offer cross-replica deduplication.
* Show hits, misses, coalesced replays, bypass reasons, avoided answer calls, memory use, evictions and expiry. Compute hit rate as hits divided by hits plus misses. Show coalescing separately. Label any cost avoided as an estimate, using only a known source charge or complete estimate and reporting missing coverage. Keep provider cached tokens and classifier hits separate. Never put prompts, digests or token IDs in metric labels.

## Acceptance checks

1. Validate operator, workspace, alias and nested policy combinations, direct models, version restore, TTL bounds, stale edits, bypasses and disabled defaults in API and browser tests.
2. Prove same-token replay, isolation across keys, sessions, workspaces and grants, invalidation on policy edits and purge, and distinct results for changed page, schema order, limits, streaming or sampling. Verify one request cannot obtain another caller's trace or echoed input.
3. Race identical requests with different idempotency keys and provider concurrency one. Expect one inference, one charge, separate traces and zero replay usage. Test same-key duplicates, revoked waiters, cancellation, leader failure, timeout, cache saturation and purge during generation.
4. Exercise JSON and SSE with delayed first output, interrupted streams, failed accounting, oversize replies, refusals, rejected schemas, live search, failover and recovery. Verify no result is published prematurely and no reservations leak. Confirm Playground Regenerate calls the provider and failed history writes never populate the cache.
5. Inspect outbound requests with test providers. Same instructions and changed pages reuse only the scoped hint. Verify a fallback receives only its own adapter's fields. Test disabled, unpriced and explicitly permitted writes. Confirm accurate provider read/write pricing and zero new spending on local replay.
6. Run isolated PostgreSQL integration tests, generated client checks, browser tests and a warm/cold comparison with provider calls counted. Report gateway latency separately from simulated inference time.

The builder may choose internal module boundaries, eviction structures, metric names and visual layout within the existing workspace components. The public behaviour and isolation rules above are the acceptance criteria.
