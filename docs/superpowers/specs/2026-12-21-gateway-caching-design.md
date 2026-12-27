# Pluggable gateway response and prompt caching

Proposed for review · 21 December 2026

## Behaviour

An application can opt a summarizer into two independent optimizations. **Response caching** lets the gateway reuse a completed answer. **Provider prompt caching** lets a provider reuse work on a stable prefix while generating a new answer. Identical requests can also share one live generation without retaining an answer for later.

The alias decides **when** an answer may be reused. A named **cache connection** in the workspace decides **where** an answer can be stored and which routers can coordinate. The first release uses **memory only**. Users can add, test, edit and assign a connection from the UI without editing deployment files, writing JSON or restarting the router. A future Redis connection can become the workspace default without changing inheriting aliases or their clients. Adding a vector index leaves exact matching intact.

| Request under the same token and policy | Gateway result | New inference |
| --- | --- | --- |
| First summary of page A | `MISS` | One normal generation |
| Same page A while the first request is running | `COALESCED` after the first succeeds | None for the waiting caller |
| Same page A within the lifetime of the entry | `HIT` | None |
| Same instructions, different page B | `MISS` | Fresh answer, possibly with a provider prefix hit |
| Same page A after a schema change, expiry or token rotation | `MISS` | Fresh answer |
| Caller requests a bypass | `BYPASS` | Fresh answer, no response cache read or write |
| Caller requests a refresh | `REFRESH` | Fresh answer, replace the matching entry on success |

Each row assumes an authorized, eligible text request in exact mode within one healthy coordination scope. The gateway can still retry or fail over within a single live execution. An exact match can repeat a randomized answer. Use bypass when variety matters.

## Approaches

* **Two independent layers with pluggable stores and in-flight deduplication** is the selected direction. Memory needs no additional service and fits the single router in the [deployment manifest](../../../deploy/router.yaml). Entries and in-flight requests stay local to the process. Sharing completed entries through Redis would add infrastructure. Sharing live work would also require cross-router coordination. Defer both implementations.
* **Exact caching alone** simplifies delivery but saves no prefix work across different pages. The [OpenRouter response cache](https://openrouter.ai/docs/guides/features/response-caching) documents per-key isolation, streaming replay, and independent billing of concurrent misses. Build the cache locally to isolate gateway tokens sharing one provider account. Do not enable a second upstream response cache.
* **One list of modes such as memory, Redis and vector** would couple matching to storage. A Redis deployment could support exact lookup, [vector search](https://redis.io/docs/latest/develop/ai/search-and-query/vectors/) or both. Use separate capabilities so an operator can change stores without changing what counts as a match. [GoModel](https://gomodel.enterpilot.io/docs/features/cache) also separates the embedder from the vector store.

The first release includes a bounded memory store, a local coordinator, contracts for shared storage and vector search, and tests with substitute implementations. Defer Redis clients, distributed leases, embeddings, vector databases and semantic replay. Similar pages can differ in one price, date or conclusion. Keep summaries exact. This design makes no assumption about OpenRouter's internal storage.

## Connecting a cache in the UI

Give **Caching** its own navigation entry in the account and workspace, following the existing [navigation and workspace conventions](../../../frontend/src/ui/README.md). Keep Budgets directly accessible. Cache connections have their own list because they serve multiple providers and aliases. Putting their setup inside a single alias would make sharing, usage and deletion harder to discover.

1. In **Account → Caching**, choose default response and provider prompt policies for all current and future workspaces belonging to this account. Set the default reuse mode and lifetime. Show which gateway limits apply. Account settings never grant access to another account's caches.
2. In **Workspace → Caching**, the **Local** in-memory cache is ready immediately. Its presence does not enable caching. Choose **Edit defaults** to inherit or override account settings and select the workspace's default connection. Show effective settings, inherited sources, cache connections, alias usage and activity in one place.
3. Choose **Add cache** to create a separate named cache, for example **Article summaries**. Select **In memory**, enter a memory limit and maximum entry size, optionally make it the workspace default and choose **Connect cache**. Explain that restart empties this cache. No host, password or external service is required. Saving a connection alone never enables reuse.
4. **Test cache** is available for a draft or saved connection. Validate limits and perform a bounded write, read, equality check and delete with a random disposable key and short expiry in an isolated test namespace. Clean up on failure. Show success, duration or a safe error. Invalidate the displayed test result when the draft changes. The test never calls a model, changes saved configuration, displaces a real entry or affects usage and billing. Testing is optional.
5. Select **Edit** beside an alias or open **Edit alias → Caching**. Choose **Inherit**, **On** or **Off** for each layer. For responses choose **Exact responses** or **Deduplicate only**. Exact mode shows the cache connection and time to live. Show the effective values and a simple explanation of what two identical requests would do before saving. Indicate which parent disabled an option. For nested paths show “Varies by target” with each path's restrictions. Keep provider prompt reuse and permission for paid writes separate.
6. **Manage** shows memory use, entries, health, references and cache activity. Users can rename a custom connection and edit limits. Lowering a limit evicts oversized or least recently used entries as needed. **Clear** removes answers while retaining the connection, settings and chat history. **Make default** switches to any available connection, including Local, from the list or detail page. **Delete cache** removes a connection and its contents, including the starter Local cache. Confirm clearing and deletion with the scope and consequences. When deleting the current default, let the user select an available replacement in the same transaction or link to **Add cache** if there is none. Link to every explicitly bound alias, including disabled or internal aliases, and require reassignment before deletion. Inheriting aliases follow the new default.

7. **Cached responses** lists active entries for one connection. Use a structured table with target and routed model, API or Playground origin and turn, delivery format, trace, saved time, expiry, successful hit count, size and **View answer**. Search only metadata. Paginate on the server in most recently used order. Keep prompts, token IDs, internal cache keys and answers out of the listing. The signed-in workspace owner can request a single still-retained answer. Verify workspace, connection, original trace and signed payload before returning text with `Cache-Control: no-store`. Render text literally and release it on close. Neither inspection operation may promote an entry, change its expiry, count a hit or start a model call.

The **Local** connection initially uses the effective router ceilings. Additional in-memory connections start at the lower of 64 MiB or the router limit, with the router's maximum entry size. Use positive integer MiB and KiB fields respectively. Show the allowed ranges from the server, reject oversize inputs and require each entry to fit its connection. Connection limits cap usage without reserving memory. The process-wide limit applies across all connections and workspaces.

### Saving and applying settings

* Use the signed-in account and workspace routes, CSRF protection, generated API client and shared UI components.
  Follow the [provider connection flow](../../../frontend/src/features/providers/provider-form.tsx) for validation,
  testing and save feedback. Use `/o/{org_id}/caching` and `/o/{org_id}/w/{workspace_id}/caching` with add, detail and edit routes
  under the workspace. Workspace switching drops record identifiers. Inference tokens cannot administer caches.
* Store account defaults by account identity and connection definitions and overrides by workspace in PostgreSQL. Save aliases through existing alias versions. Settings survive restarts. Cached answers remain in memory. Apply changes to subsequent requests without a restart. Check the expected revision on edits, defaults and deletion. A conflict keeps the draft and requests a reload. Account edits must invalidate stale effective policies across owned workspaces. Recheck the account policy version before publishing or replaying an answer.
* Use an immutable workspace-scoped connection ID. Reserve `local` for the starter connection and persist its removal. Display names may contain spaces and must be unique after trimming and case folding within a workspace. Recreating the same name gets a fresh ID. Changing the default keeps explicit bindings intact. A name alone cannot restore a deleted binding.
* Separate the revision used to detect concurrent edits from the version used to invalidate answers. Store connection administration independently of the workspace routing revision. Renaming or resizing changes the edit revision only. Preserve entries and alias references on rename or growth. On shrink, remove oversized entries first and then the least recently used entries until within the new limit. Enforce current limits on reads and pending writes. Never extend a remaining lifetime after a resize.
* Change the answer namespace on a backend or storage destination change. Fence older fills on clear, deletion and policy invalidation. Bind reuse to the effective policy and selected connection so changing a workspace default cannot redirect a pending write. Recheck current versions at publication and replay. When only administrative metadata or limits changed, revalidate against the current limits and retain valid entries.
* Enforce references and ownership on the server, including direct API writes, alias imports and version restores. Reject unknown or foreign connections. If a historical version refers to a deleted cache, require a replacement before saving. Exports contain only connection references and policies. Never export endpoints, credentials, cached entries or prompts. Clear and deletion invalidate earlier pending writes for that scope.

## Controls and inheritance

Configure each layer independently in the UI. Use the saved settings and built-in defaults without environment overrides. Keep the existing intent classification cache and its TTL separate.

| Scope | Settings | Default |
| --- | --- | --- |
| Built-in limits | Shared router memory budget and maximum encoded entry size | 256 MiB across workspaces per router process, 512 KiB per entry |
| Account UI | Both policies, default mode and TTL across owned workspaces | Both `opt_in`, `exact`, 300 seconds |
| Workspace UI | Each layer accepts `inherit`, `off`, `opt_in`, `on`. Set response mode, connection and TTL defaults | Inherit policies, mode and TTL. Use Local initially |
| Entry alias | Each layer accepts `inherit`, `off`, `on`. Optional response mode, connection ID and TTL | Inherit |
| Nested alias | Inherit, veto a layer, narrow reuse or shorten the lifetime on that path | Inherit |

An account or workspace **Off** is absolute for its layer. Otherwise use the closest explicit default. Under **Selected aliases** (`opt_in`) only an explicitly enabled entry alias participates. Under **On by default** (`on`) eligible aliases and direct models participate unless disabled. A child cannot enable a disabled parent. Apply the shortest explicit child TTL on the chosen path. Sibling branches are independent. Account and workspace TTLs are defaults that the entry alias can replace. Accept integer lifetimes of 1–86,400 seconds. Never extend expiry on reads.

| Effective response setting | Simultaneous identical requests | Later identical request |
| --- | --- | --- |
| Policy disabled | Independent generations | Fresh answer |
| `deduplicate` | Share a live generation within the process | Fresh answer, no stored entry |
| `exact` | Share a live generation within the connection's coordination scope | Replay until expiry |

An entry can override default mode and connection independently. On a nested path, `deduplicate` caps `exact` at live sharing. An explicit child connection different from the entry's effective connection vetoes response reuse on that path. Never redirect an answer to a different store through a child. Resolve restrictions before sharing any answer. Retain saved TTL and connection settings when persistence is disabled.

For example, with the initial `opt_in` policy, a `summarize` alias can enable exact responses for an hour and leave the rest of the workspace unchanged. If it routes through `private` with caching off, that branch cannot populate the cache. A path through `short` with a 90-second cap can retain the answer for at most 90 seconds. Setting the account response policy to `off` stops reuse on both paths while preserving the saved settings.

The summarizer's API representation and export would include this policy.

```json
{
  "cache": {
    "response": { "policy": "on", "mode": "exact", "ttl_seconds": 3600 },
    "prompt": { "policy": "on" }
  }
}
```

An alias can explicitly pin `"connection_id": "local"` while the starter connection exists in `cache.response` to keep storage on the router when the workspace default changes. For sensitive workloads, set `"mode": "deduplicate"` to skip all response stores. Prompt hints have their own controls. Disabling response retention does not disable provider caching or existing chat history.

## Connection drivers and extension points

The sole production driver, `memory`, supports many named workspace connections. Each combines a bounded memory store and a process-local coordinator. It requires no new services, dependencies or secrets. Show the single available storage choice as “In memory · this router”. Do not show Redis or semantic controls. Use one authoritative answer store per connection.

The registry exposes supported driver types, fields, capabilities, defaults and limits to the UI. Operators control which drivers are installed. Workspace owners manage named connections to those drivers from **Caching**. Register a typed settings model and test routine with each driver. Reject duplicate driver keys, incompatible capabilities and invalid gateway defaults at startup. Reject unknown modes, drivers and unsupported options on save. If a previously saved driver's implementation becomes unavailable, flag the connection and bypass response reuse until corrected. Never silently substitute another store.

Future external drivers expose setup in the same **Add cache** flow. Provide endpoint, TLS, authentication and optional index or embedding fields only for drivers that need them. Check permitted destinations on test and use. Store secrets through the existing encrypted credential mechanism. Return redacted connection status only. Require fresh credentials for a changed destination. Never accept arbitrary imports or forward connection settings from aliases or inference headers.

Use typed interfaces and asynchronous I/O with explicit driver registries and validated configuration, following the gateway's [existing registry pattern](../../../backend/runtime/price_feeds/__init__.py). Register trusted factories at application startup. The [router](../../../backend/runtime/service.py) owns shared clients, pools and memory limits across workspace application rebuilds, and closes them on shutdown. Adding a driver involves its factory, configuration and contract tests. No driver-specific branches belong in chat handlers, policy inheritance, billing or delivery.

| Component | Contract | First release |
| --- | --- | --- |
| `MatchStrategy` | Describe required capabilities, derive scoped lookup keys, propose candidates and prepare writes | Exact match. Deduplicate-only skips stored lookup and writes |
| `ResponseStore` | Read a versioned entry, conditionally publish with expiry, delete a specific generation, purge a scope and report health | Memory plus a shared-store test double |
| `InFlightCoordinator` | Acquire or join, signal dispatch and completion, wait with deadline, release only the current owner's claim | Process-local |
| `EmbeddingProvider` | Return a vector with model version, dimensions and usage for explicitly permitted input | Interface and test double |
| `VectorIndex` | Upsert a scoped vector and generation reference, search within a partition with a limit, delete by generation or scope | Interface and test double |
| `PromptCacheAdapter` | Add supported hints to a copy of the chosen provider request and expose cache usage | Verified OpenAI and OpenRouter targets |

The gateway owns eligibility, partitioning, validation, accounting, expiry limits and invalidation. Drivers exchange opaque identifiers and versioned data. They cannot authorize a replay or dispatch inference. Keep serialized answers portable and size bounded. Reject unknown formats, invalid bindings, corrupt data and expired records. Include connection identity, storage namespace version, effective policy, mode and encoding version in the cache partition. Exclude the display name and capacity settings. A backend change starts cold. Never migrate old answers automatically.

### Future shared storage

Design the asynchronous store contract so Redis can implement it directly. Pass opaque keys, bounded versioned bytes, a relative TTL, generation identifiers and scope tags. Return the remaining lifetime on reads. Never pass a Python object reference, process-local clock reading, open stream or database session across this boundary. An entry contains an allowlisted answer, routing binding and minimal metadata. A store can report a miss, a rejected stale write or unavailability independently. A backend error before lookup bypasses optional reuse and preserves normal admission. A failed write never fails a delivered answer.

A future Redis connection can use a local coordinator to share completed entries. Concurrent misses can still dispatch on different routers. Cross-router deduplication needs a separately registered coordinator with expiring ownership, conditional publication, bounded waits and safe recovery from lost ownership. See [Redis lease ownership](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/). A shared deployment must also propagate invalidation across routers, protect stored content and use a stable secret and namespace per deployment. Do not advertise these guarantees for in-memory connections.

### Future semantic matching

A workspace owner could attach an embedder and an index such as [pgvector](https://github.com/pgvector/pgvector) or Redis vector search to a connection. Enable `semantic` only when a registered strategy and both capabilities exist. Reject `semantic` today. No embedding calls, vector database requirement or similarity controls in the initial release.

The future strategy must try exact lookup first. Search only within the same authorized partition. Keep instructions, previous turns, parameters, schema, delivery, route constraints and embedding model/version identical. Only an explicitly eligible final text question may vary. The index returns scored references. Re-read the matching generation from the authoritative response store, validate the invariant fields and route, and enforce expiry and the alias threshold before replay. A stale reference cannot resurrect a purged answer. Exact coalescing always uses the full request. Never merge two live requests by similarity. Treat embeddings as sensitive and account for any paid embedding call separately, even on a semantic hit.

## Request contract

* `X-AI-Cache: bypass` retains today's classifier bypass. It also skips response reads, writes and waiting. Honour request `Cache-Control: no-store` and `no-cache` as response-cache bypasses. Keep response `Cache-Control: no-store` for clients and intermediaries.
* `X-AI-Cache: refresh` skips the stored answer, generates fresh output and replaces that key only on a successful, eligible fill. Ordinary requests may still read the previous valid entry during refresh. Coalesce simultaneous refreshes separately from ordinary misses. A failed refresh leaves the previous answer and its original expiry intact. A late fill cannot replace a newer successful refresh. A bypass directive wins over refresh. Where storage is disabled, refresh acts as bypass.
* `X-AI-Cache-TTL: 60` can shorten an enabled lifetime. Reject duplicate, malformed or out-of-range values with HTTP 400. A longer TTL cannot extend policy. Requests cannot override a disabled layer. Keep these headers inside the gateway.
* `X-AI-Prompt-Cache: bypass` suppresses gateway-added prompt hints independently. Bypassing response reuse alone still allows prefix reuse on a fresh generation. Suppressing hints cannot guarantee that a provider disables its own automatic caching.
* Return `X-AI-Cache-Status` as `MISS`, `HIT`, `COALESCED`, `REFRESH` or `BYPASS` on successful chat responses. Include `X-AI-Cache-Age` and remaining `X-AI-Cache-TTL` in seconds for stored hits. A miss means a lookup found no usable entry. A refresh means a fresh generation was requested. Neither status guarantees publication. A deduplicate-only leader returns `BYPASS` with reason `deduplicate_only` in its trace. Followers return `COALESCED` without promising future retention. Reject duplicate or unsupported gateway cache directives with HTTP 400.
* Cache a completed step independently. Retain only its normalized answer and routing metadata with a digest of the actual inputs. In Playground, typing the same prompt on an eligible, unedited turn with unchanged settings repeats its input. Indicate this in the composer and offer **Send as follow-up** for context-dependent requests such as “continue”. **Repeat turn** can also target a saved earlier step. A new follow-up after an intervening step includes that context, even if the text matches an older message. Show the cache decision on each turn while the trace is available. Do not add a separate prompt mode.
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

The local coordinator owns one process-wide map of pending operations keyed by the isolated request digest and whether this is a refresh. Join before provider capacity checks so an occupied provider slot does not turn the duplicate into a second dispatch or an unnecessary failover. Recheck the store after obtaining leadership on a miss to close the race with a just-completed fill. Resolve the effective child policy before sharing. If the selected path opts out, release waiters immediately to route independently.

For `deduplicate`, skip stored reads and writes entirely. The coordinator closes the group at completion and hands the validated answer only to callers already waiting. Release the temporary buffer when they finish or time out. A later caller starts a new generation even while an earlier follower is still reading. A nested restriction can narrow a live fill to this behaviour. Never convert a storage failure into permission to retain a temporary result.

* The first caller owns the live execution and its ordinary provider reservations. Others wait for a completion signal. No database lock, transaction, provider slot or spending reservation is held by a waiter. Each caller keeps its own project limits, deadline, cancellation, identity, idempotency key and trace.
* After waiting, recheck authorization, revision, policy, entry binding and expiry. Admit a replay as its own request. A reused live idempotency key still yields the existing duplicate response at admission. Distinct keys may share a generation. A waiting caller disconnecting never cancels another caller.
* Before returning any shared failure or invalidation, check each still-connected waiter's own deadline, authorization, workspace revision and duplicate key under the usual admission ordering. A revoked credential, changed workspace or duplicate key returns its normal error first. An authorization lookup failure returns the gateway's normal configuration error. A waiter that never reaches replay or live admission keeps the initial project rate count and access log only. Release its local project slot. Create no token request charge, execution trace, idempotency record, database lease or spending hold.
* If a purge or rejected answer invalidates a generation before the waiter starts replay, return HTTP 409 `cache_fill_invalidated` with `X-Should-Retry: false` after those caller checks. Never automatically dispatch a replacement for that waiter. A new, explicit request can generate a fresh answer. Once delivery begins, finish that response under normal delivery rules.
* Wake waiters on every exit. If the first caller cancels or fails its own admission before dispatch, elect at most one waiting caller to retry admission under its own credentials and deadline. A shared validation or permission error follows the usual rejection path. No failed result is stored.
* After dispatch, never automatically retry a failed generation on behalf of waiting callers. Return the sanitized terminal error for a definitive failure such as `output_validation_failed`. For cancellation, uncertain delivery or unconfirmed settlement return HTTP 503 `cache_fill_interrupted` with `X-Should-Retry: false`. Share no original body, provider details or trace. A subsequent explicit request can try again.
* For a valid but uncacheable result such as an oversized answer, release waiters to ordinary routing within their own deadlines. Bound pending keys, followers and capture memory. At capacity skip optional caching. The one-generation guarantee applies to eligible successful fills within these limits.
* Capture an allowlisted answer or normalized SSE deltas only. A live stream forwards immediately while capturing within the size bound. Publish only after all choices finish with `stop`, accounting commits and the final `[DONE]` is sent successfully. Followers wait for completion and then receive a replay. No partial live fan-out. Maintain separate entries for streamed and JSON requests.
* Generate a fresh completion ID, timestamp, request ID and trace per caller. Rebuild visible input from the current request, honour `include_input`, and attach only that caller's routing details. Return zero prompt, completion and total usage on hits and coalesced replays. SSE includes zeroed usage only when requested. Never replay the original trace, provider headers, usage or input echo.
* Preserve the top-level requested model and the successful concrete model in the new routing trace for clients such as [Shipyard](../../../examples/shipyard/README.md). Mark the replayed attempt as successful with `dispatched: false` and its cache status. Exclude replays from performance rankings, routing quality history, recommendations and controlled rollout comparisons. Keep them visible in request totals and feedback.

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
* Maintain a byte-bounded in-memory LRU shared by the router's workspace applications. Cap metadata, entry count, trace references and in-flight buffers as well as payload size. Use monotonic expiries, periodic expiry removal and read-time checks. Restart clears entries. No raw requests, generated answers or session IDs go into cache-related database records, logs or metrics. Answers in memory can still contain sensitive text.
* Support workspace, connection and alias purges. Invalidate every path through a purged alias, including requests through parents. Automatically invalidate on token revocation, Playground chat deletion, workspace or alias deletion, alias disablement, and disabling response caching. Apply after the corresponding database mutation commits. Invalidate matching pending writes and recheck before replay. A slow request may finish for its original caller but cannot restore purged content. Physical cleanup, coalescing and manual purges cover this process for memory connections. Authorization and revision checks still apply on every router.
* After authorized `POST /v1/feedback` commits `accepted: false`, evict the corresponding generation, whether the caller reviewed the original, a hit or a coalesced answer. Associate each trace privately with the same opaque generation. Use conditional deletion so late feedback cannot evict a replacement. Cover the interval between trace settlement and publication. Forget references on expiry, eviction or purge. If bounded tracking fills up, skip or evict the affected entry. An accepted correction never restores an evicted answer. Feedback on a bypass cannot affect another entry.
* Show hits, misses, refreshes, coalesced replays, bypass reasons, avoided answer calls, memory use, backend errors, evictions and expiry. Compute hit rate as hits divided by hits plus misses. Show coalescing separately. Label any cost avoided as an estimate, using only a known source charge or complete estimate and reporting missing coverage. Keep provider cached tokens and classifier hits separate. Never put prompts, digests or token IDs in metric labels.

## Acceptance checks

1. Validate default, account, workspace, alias and nested policy combinations, direct models, version restore, TTL bounds, stale edits, bypasses and disabled defaults in API and browser tests. Prove account policy changes reach existing and new workspaces and never change another account.
2. Prove same-token replay, isolation across keys, sessions, workspaces and grants, invalidation on policy edits and purge, and distinct results for changed page, schema order, limits, streaming or sampling. Verify one request cannot obtain another caller's trace or echoed input.
3. Race identical requests with different idempotency keys and provider concurrency one. Expect one inference, one charge, separate traces and zero replay usage. Test same-key duplicates, revoked waiters, cancellation, leader failure, timeout, cache saturation and purge during generation.
4. Exercise JSON and SSE with delayed first output, interrupted streams, failed accounting, oversize replies, refusals, rejected schemas, live search, failover and recovery. Verify no result is published prematurely and no reservations leak. Verify Playground Send and Repeat turn reuse identical steps, including an earlier saved step. Confirm that changed context or parameters miss, Regenerate calls the provider and failed history writes never populate the cache.
5. Inspect outbound requests with test providers. Same instructions and changed pages reuse only the scoped hint. Verify a fallback receives only its own adapter's fields. Test disabled, unpriced and explicitly permitted writes. Confirm accurate provider read/write pricing and zero new spending on local replay.
6. Verify deduplication without retention, refresh success and failure, stale refresh races, rejection from original and replay traces, stale feedback after replacement, revocation, deletion and alias disablement during a fill. Race purge and rejection against waiting callers. Prove caller-specific errors take precedence over shared failures and invalidation never triggers a paid retry. Check Shipyard-compatible traces and unchanged model quality statistics.
7. Run the same store contract suite against memory and a test-only serialized shared store. Swap factories without changing chat handlers or alias policy. Cover conditional writes, expiry, stale generations, scoped purge, corrupt values, timeouts, shutdown and driver failure. Exercise a fake embedder and scoped vector index for isolation, expiry and stale references. Verify production rejects unavailable drivers and semantic mode and never contacts a remote cache or embedder.
8. In desktop and mobile browser tests, add, test, edit and clear a cache, set a default, bind an alias and delete a cache, including a default with simultaneous replacement. Test duplicate names, concurrent edits, unavailable drivers, foreign IDs, usage limits, in-use deletion and recreation. Verify testing leaves no customer entries, metrics or charges. Restart the router and verify saved connections and policies remain while answers are cleared. Verify connection changes and hard disables during generation. Prove renames and increases preserve hits, shrinkage only evicts required entries and an in-flight response obeys a newly lowered entry limit.
9. Run isolated PostgreSQL integration tests, generated client checks, browser tests and a warm/cold comparison with provider calls counted. Report gateway latency separately from simulated inference time.

The builder may choose internal module boundaries, eviction structures, metric names and visual layout within the existing workspace components. The public behaviour and isolation rules above are the acceptance criteria.
