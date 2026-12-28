# Reliability and operations

Use this guide when integrating a worker, deploying AI Gateway or deciding whether a change is safe to release. Start with the [v1 HTTP contract](api-v1.md) for client behavior. The [local setup](../README.md#start-locally) covers deployment settings.

## Release checks

Run the [checkout test commands](../README.md#deployment-and-tests) with Docker, Chrome, Node, uv and Python available. Keep the candidate image tag separate from any running development stack. The PostgreSQL suite creates a disposable container on loopback and a fresh schema per test. The image checks run with synthetic credentials and an offline provider. Neither check requires a user token.

```sh
bash scripts/check-python.sh
shellcheck backend/entrypoint.sh scripts/*.sh scripts/ci/*.sh
bash scripts/check-monitoring.sh
docker compose --env-file .env.example config --quiet
kubectl kustomize deploy >/dev/null
uv run --project backend --locked python scripts/benchmark.py examples/benchmark.json
npm --prefix frontend audit --omit=dev --audit-level=high
npm --prefix backend audit --omit=dev --audit-level=high
trivy image --scanners vuln --severity HIGH,CRITICAL --exit-code 1 ai-gateway:check
```

The example benchmark is a dry run. `--preflight` contacts a configured router. `--run` sends potentially billable requests. The workspace browser suite intercepts requests and uses synthetic identities. CI also checks Orval regeneration, executes PostgreSQL tests, builds images and runs `scripts/ci/smoke-codex.sh`, which includes database recovery. Verify each architecture you will ship and record the tested image digest. Check scanner support for the exact OS version and review any unscanned components.

Run `bash scripts/test-postgres.sh --browser` after building the frontend to test the compiled pages with a live loopback API, synthetic identity and upstream, and a temporary PostgreSQL database. The test checks that a recovered, app-rejected response can be found by its request ID and by the model on the failed attempt. The monitoring example checks require `jq` and `promtool`.

### Regressions that block release

These rows describe the failure modes exercised by the suite and the expected outcome. Each scenario runs without a real provider account.

| Priority | Reproduction | Pass condition | Test evidence |
| --- | --- | --- | --- |
| P0 | Revoke identity, change grants during discovery or revise a policy between attempts | No unauthorized dispatch. Any previous reported usage remains counted. | [Lifecycle tests](../backend/tests/test_reliability.py), [workspace tests](../backend/tests/test_workspace.py) |
| P0 | Pause the credential or revise the workspace during a quota refresh, or cross the one-hour cutoff while waiting for the owner lock | No credit reservation or consumption after a withdrawal in either Chat Completions or WebSocket delivery. An eligible unchanged account still has one attempt. | [Reset race](../backend/tests/test_reliability.py), [reset gates](../backend/tests/test_router.py) |
| P0 | Competing instances use the same credential and job key, or an SDK receives a validation 502 | One admitted job. No silent SDK replay of a withheld answer. No cross-workspace collision. | [Lifecycle](../backend/tests/test_reliability.py), [client contract](../backend/tests/test_client_contract.py) |
| P0 | Reject an answer, exhaust quota during classification, interrupt a stream or cancel twice during admission | No failed validated answer reaches the caller. No successful stream terminator after interruption. Preserve known usage and release capacity. | [Execution tests](../backend/tests/test_alias_execution.py), [lifecycle](../backend/tests/test_reliability.py) |
| P0 | Concurrent settlement, revocation, rotation, malformed or incomplete replies | Count each reported total once, including auxiliary calls. Mark missing usage unknown. Do not charge a replacement connection. | [Lifecycle](../backend/tests/test_reliability.py), [adapters](../backend/tests/test_client_contract.py) |
| P1 | Replay a structured case over a direct model and a failover alias, including a rejected first answer | Preflight sends zero inferences. Fixed and routed outputs pass the same application checks. Extra attempts appear in totals. | [Client contract](../backend/tests/test_client_contract.py), [benchmark](../backend/tests/test_benchmark.py) |
| P1 | Reorder discovery with equal scores, change reasoning levels or send an unsupported schema | Stable ranking given the same inputs, policy, capacity, metrics and classification. OPTIONS and preflight reflect the constraints. | [Routing](../backend/tests/test_routing.py), [client contract](../backend/tests/test_client_contract.py) |
| P2 | Reuse a warm two-member catalog and an unrelated public feed | No repeated provider catalog calls on a warm hit. At most 2, 7 and 8 application SQL statements for preflight, direct and validated requests in the fixture. | [Lifecycle](../backend/tests/test_reliability.py), [metadata](../backend/tests/test_metadata.py) |
| P3 | Upgrade populated PostgreSQL, stop it at boot or during service, terminate with an active request | Migrations are repeatable, the old credential still works, readiness withdraws and recovers, completed jobs stay deduplicated across restart. | [Router](../backend/tests/test_router.py), [drain and restart](../scripts/ci/http-smoke.py), [DB outage](../scripts/ci/smoke-recovery.sh) |
| P4 | Change provider translation, runtime image, Codex CLI or workspace schemas | Re-run the same client and image checks. Reject drift in the generated client, lost usage, missing validation observations or changed access boundaries. | [Image checks](../scripts/ci/smoke-codex.sh), [workflow](../.github/workflows/ci.yml) |

Separate router correctness from model quality. For instance, the supplied Shipyard run reported 16/16 structurally valid routed answers and 15/16 accepted answers. The missed requirement was an exact supporting quotation. The application owns that check. In a paired evaluation keep the original schemas, isolate benchmark credentials, rotate arm order, include unsuccessful attempts in consumption, and compare acceptance before latency or tokens per accepted result. Do not promote a policy on speed alone. The [checked-in scenarios](../backend/tests/test_shipyard_routes.py) and the synthetic extract-and-escalate case test mechanics. They do not measure live output quality.

### Offline compatibility check

The measurements below predate the switch to aliases. The historical names refer to the original benchmark configurations. For new comparisons, use a direct model ID and a published alias.

A separate local check replayed two historical consumer datasets through the production HTTP handlers backed by disposable PostgreSQL. The upstream transport returned recorded JSON objects serialized again for the test. The original datasets remain outside the repository.

| Evidence | What the check established |
| --- | --- |
| DevFeed | The archived contract report recorded 14/48 cases compatible with validation. Preflight at the time accepted 48/48 through a pool and 48/48 through a validated route, without generating answers. All 46 recorded objects passed both paths. Two search cases had no archived output. |
| Shipyard | All five original provider and validation schema pairs passed preflight. All 201 available objects passed the matching structural checks. The archive contained another 43 requests without answers. |
| Negative controls | A 500-character value passed. At 501 characters the response was withheld. An unexpected JSON root type was also withheld. Both failures returned 502 without answer content. |
| Counters | The measurement ledger checked all 293 replays and three controls, including the two expected failures. Token accounting retained 92 missing reports as unknown. No active reservations remained. |

These results establish local schema handling and measurement coverage. They do not show that a provider accepts a generation schema, that a stored value preserves the original wire encoding, or that an answer is factually correct. To repeat the method for another consumer, use an isolated fixture like [the replay contract test](../backend/tests/test_client_contract.py), supply the original schemas and approved sample outputs, include a boundary failure, and compare both application acceptance and database counters. Keep sensitive examples out of source control.

## Measuring local overhead

```sh
PROFILE_TELEMETRY=local PROFILE_REQUESTS=120 PROFILE_SOAK=1000 bash scripts/test-postgres.sh --profile
PROFILE_TELEMETRY=collector PROFILE_REQUESTS=120 bash scripts/test-postgres.sh --profile
PROFILE_TELEMETRY=outage PROFILE_REQUESTS=120 bash scripts/test-postgres.sh --profile
PROFILE_PUBLIC=1 PROFILE_REQUESTS=250 PROFILE_SOAK=3000 bash scripts/test-postgres.sh --profile
```

The [profiler](../backend/tests/profile_router.py) uses the real ASGI application, disposable PostgreSQL 19 and a synthetic HTTP transport with immediate answers. The fixture has one workspace, one credential, two upstream connections, a small locally validated object and about 4 MB of unrelated catalog entries. `PROFILE_PUBLIC=1` uses a built-in provider identity to exercise reference lookup, still with mocked upstream I/O. The first request per case and five warmups are outside the timed sample. Timing includes authentication, scheduling, validation, accounting and ASGI delivery. It excludes the network to a real model, TLS, external clients and startup.

The default `local` run includes in-app monitoring and final-delivery writes. The `collector` and `outage` modes exercise the private sampler and 100% trace export to a temporary loopback receiver or a closed port. The test checks delivery rows, token settlement and reservation release in each mode. Check the telemetry line for accepted and dropped traces.

### Responses latency

Run `PROFILE_REQUESTS=100 bash scripts/test-postgres.sh --profile-responses` for the [Responses profile](../backend/tests/profile_responses.py). It posts `hi` with `store: false` to a direct model and a two-target failover alias. Each timed request must reach the mock provider exactly once. Five warm-ups per case prime the catalog and connection pool. The stream timer records the first text delta at the ASGI send boundary. Total time includes the final gateway work before the client call returns.

The baseline was `82639dd`. The change runs small JSON operations inline, keeping conversation expansion and large payloads on workers. Each cell shows the median of three run-level measurements before → after. Runs used separate schemas on the same disposable PostgreSQL 17 instance with the Python process pinned to CPUs 2–5. Run order was baseline, updated, updated, baseline, baseline, updated. Each run covered 100 requests per case, in batches of one or four. The 4,800 timed requests used immediate synthetic provider replies and no external network or model generation.

| Target | Callers | Mode | p50 ms | p95 ms | First text p50 ms | Requests/s |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| Direct | 1 | JSON | 13.24 → 12.27 | 19.08 → 18.75 | — | 71.89 → 77.76 |
| Direct | 1 | Stream | 15.33 → 12.37 | 21.44 → 18.99 | 9.63 → 7.78 | 64.47 → 74.85 |
| Alias | 1 | JSON | 16.45 → 16.04 | 24.56 → 21.97 | — | 57.40 → 60.84 |
| Alias | 1 | Stream | 17.94 → 16.39 | 25.43 → 22.87 | 12.46 → 11.14 | 51.93 → 59.22 |
| Direct | 4 | JSON | 32.05 → 25.61 | 41.22 → 36.10 | — | 101.12 → 122.30 |
| Direct | 4 | Stream | 30.50 → 27.52 | 39.37 → 36.65 | 20.65 → 18.16 | 109.92 → 109.04 |
| Alias | 4 | JSON | 39.20 → 37.28 | 49.57 → 43.14 | — | 82.54 → 97.09 |
| Alias | 4 | Stream | 40.42 → 38.62 | 50.17 → 48.74 | 31.07 → 28.80 | 88.40 → 91.35 |

Host load varied. Direct JSON single-caller p50 ranged from 11.75 to 28.40 ms before and 11.78 to 12.92 ms after. Small differences, including the 0.8% decrease in direct streaming throughput at four callers, may be noise. An isolated check of `chat_protocol.payload` plus `protocols.output.deliver` for the same direct JSON fixture took 0.268 → 0.040 ms at p50 over 2,000 iterations after 100 warm-ups. This isolates the three avoided worker handoffs. The full request timings also include database and scheduling costs.

### Alias candidate ranking

The next comparison used `783628e` as the baseline. Ranking now reuses the root request options within a single pass and reads set-backed catalogs without copying them for each target. Applying a flat policy usually runs inline. Nested policies, schema comparison and image processing still use workers. Quotas, circuit state, permissions and candidate costs are checked on each pass.

Separate whole-run comparisons were noisy. Even the unchanged direct JSON path moved by 24% at one caller. To limit drift, a temporary harness ran two copies of the Responses profile on the same CPUs with separate database schemas and alternated the versions every four requests, reversing which version ran first each round. The table reports baseline → updated for 400 timed, uncached `hi` requests per version per case, 3,200 total. Synchronization time was excluded. The synthetic upstream responded immediately.

| Callers | Mode | p50 ms | p95 ms | First text p50 ms | Requests/s |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | JSON | 16.29 → 15.67 | 22.69 → 22.85 | — | 58.84 → 60.97 |
| 1 | Stream | 17.99 → 17.64 | 26.29 → 26.43 | 12.78 → 12.17 | 52.26 → 53.89 |
| 4 | JSON | 39.96 → 36.86 | 53.98 → 51.12 | — | 85.25 → 90.50 |
| 4 | Stream | 44.71 → 41.54 | 61.09 → 60.25 | 33.75 → 31.13 | 79.15 → 82.37 |

Single-caller p95 rose slightly in both modes. An isolated two-target test over 1,000 iterations after 100 warm-ups measured median ranking time of 0.133 → 0.131 ms with one model per catalog and 0.525 → 0.131 ms with 10,000 models per catalog. Both targets pinned one model. Applying the selected flat policy took 0.127 → 0.003 ms including scheduling.

### Live availability reads for aliases

Requests on the same event loop and database engine can share a pending quota and circuit read when their workspace, revision and connection set match. Sharing ends before SQL execution. A retry arriving after dispatch starts a new read. Each caller still applies its own account quota reports.

Compared with `bc54b17`, the pooled PostgreSQL 17 profile alternated versions every four requests. Each case used five warm-ups and 400 timed uncached Responses requests per version with input `hi` and alias `test`. Every request reached the mock provider. Times exclude external inference and network latency.

| Callers | Mode | Availability queries | p50 ms | p95 ms | First text p50 ms | Requests/s |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | JSON | 400 → 400 | 19.07 → 18.85 | 26.74 → 27.26 | — | 50.92 → 51.49 |
| 1 | Stream | 400 → 400 | 19.14 → 19.89 | 27.29 → 28.16 | 13.24 → 14.03 | 50.40 → 48.39 |
| 4 | JSON | 400 → 237 | 36.10 → 36.41 | 48.98 → 48.27 | — | 92.68 → 93.96 |
| 4 | Stream | 400 → 209 | 37.85 → 36.76 | 48.95 → 49.73 | 27.77 → 27.16 | 93.55 → 94.71 |

Four concurrent callers issued 44.25% fewer availability statements across both modes. Latency changes were mixed in this run, including slower single-caller streaming.

### Admission and database checkout

The Responses profile uses the gateway's connection health checks by default. At `59ee0c7` every reused connection was pinged. Earlier profiles omitted this check. Set `PROFILE_PRE_PING=0` for a diagnostic run with the check disabled in the test pool only.

The profiler reports `phase_p50_ms` using monotonic timings. Admission includes setup, checkout and the work after checkout through commit and cleanup. Authorization is part of that work and includes registration, lock waits and client scheduling. Settlement checks out a connection later. The columns overlap and their medians should not be added.

At `25792e6`, four runs used 160 timed requests per case, a shared test token, separate schemas on PostgreSQL 17 and CPUs 2–5. Health checks ran off, on, on, off. Each value is the mean of two run-level medians in milliseconds. Only the last column disables health checks.

| Target | Callers | Mode | Admission checkout | Authorization | After checkout | Admission total | Settlement checkout | Response | Response without check |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct | 1 | JSON | 0.66 | 2.36 | 3.54 | 4.66 | 0.63 | 13.95 | 13.46 |
| Direct | 1 | Stream | 0.64 | 2.39 | 3.55 | 4.58 | 0.64 | 13.72 | 12.73 |
| Alias | 1 | JSON | 0.56 | 2.34 | 3.39 | 4.39 | 0.56 | 15.52 | 14.47 |
| Alias | 1 | Stream | 0.59 | 2.44 | 3.52 | 4.54 | 0.59 | 16.88 | 14.82 |
| Direct | 4 | JSON | 1.43 | 6.42 | 8.36 | 10.59 | 0.75 | 27.83 | 26.61 |
| Direct | 4 | Stream | 1.38 | 6.43 | 8.17 | 10.21 | 0.78 | 26.72 | 25.94 |
| Alias | 4 | JSON | 1.49 | 6.70 | 8.69 | 11.13 | 0.75 | 36.69 | 31.29 |
| Alias | 4 | Stream | 1.44 | 7.35 | 9.66 | 12.36 | 0.98 | 38.77 | 32.24 |

The diagnostic changes every checkout in the test pool. Response differences also include scheduling and contention effects.

### Concurrent registration and capacity locks

Use `PROFILE_TOKENS=independent PROFILE_REQUESTS=200 bash scripts/test-postgres.sh --profile-responses` to give each concurrent caller a distinct token. The default `shared` mode uses one token. Both modes share the same project and provider limits.

Migration 048 lets PostgreSQL commit eligible unbudgeted registrations at statement completion. Token, project and provider locks still protect the capacity checks and writes. A budget detected during registration rolls back the attempted writes before the gateway repeats admission in a transaction. The admission tests verify lock availability from another connection, budget rejection without leftover writes and concurrent capacity checks.

The paired comparison against `59ee0c7` alternated versions every four requests and reversed the order each round. Each version handled 200 timed uncached `hi` requests per case after five warm-ups, with four concurrent callers, pool health checks enabled, separate PostgreSQL 17 schemas and CPUs 2–5. Every request reached the mock provider. Times are milliseconds. Authorization includes execution and scheduling as well as lock waits.

| Tokens | Target | Mode | Authorization p50 | Admission p50 | Response p50 | Response p95 | First text p50 | Requests/s |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Direct | JSON | 6.48 → 4.29 | 11.08 → 8.30 | 29.69 → 27.27 | 39.85 → 37.51 | — | 112.24 → 121.58 |
| 1 | Direct | Stream | 8.19 → 5.00 | 14.38 → 9.83 | 37.98 → 33.87 | 58.08 → 54.81 | 26.80 → 23.77 | 83.90 → 93.60 |
| 1 | Alias | JSON | 6.49 → 4.22 | 11.29 → 8.14 | 37.26 → 35.55 | 51.29 → 45.21 | — | 94.01 → 100.22 |
| 1 | Alias | Stream | 6.65 → 4.27 | 11.24 → 7.87 | 36.37 → 33.83 | 49.77 → 42.63 | 27.93 → 25.98 | 96.51 → 104.25 |
| 4 | Direct | JSON | 5.95 → 4.20 | 10.33 → 7.61 | 25.89 → 25.90 | 37.75 → 37.40 | — | 123.47 → 126.04 |
| 4 | Direct | Stream | 7.14 → 4.12 | 12.03 → 8.17 | 30.81 → 27.99 | 40.76 → 39.45 | 22.77 → 19.27 | 104.15 → 111.39 |
| 4 | Alias | JSON | 7.06 → 4.53 | 11.57 → 8.29 | 37.02 → 35.50 | 51.11 → 48.84 | — | 93.79 → 98.75 |
| 4 | Alias | Stream | 7.29 → 4.52 | 12.66 → 8.53 | 38.78 → 36.91 | 55.53 → 52.93 | 31.76 → 27.44 | 87.71 → 94.09 |

Authorization improved in all eight cases. Splitting tokens alone had mixed effects. The direct JSON median with four tokens was essentially unchanged. These measurements cover gateway overhead and exclude external inference.

### Settlement and accounting locks

Migration 049 lets eligible successful calls settle the receipt, usage counters, trace, capacity lease and model measurement in one PostgreSQL statement. The database releases locks when the statement completes. If a budget, circuit or UTC day change requires staged settlement, PostgreSQL rolls back any first-use connection row before the gateway starts the staged transaction. A failed measurement rolls back the entire statement.

The Responses profile now includes `settlement_query` and total `settlement` in `phase_p50_ms`. The query time is part of the total. Settlement follows provider output, so first text timings do not measure settlement speed.

This paired comparison against `4335381` used four concurrent callers and 200 uncached `hi` requests per version per case after five warm-ups. Versions alternated in groups of four with order reversed each round. Both used CPUs 2–5, separate PostgreSQL 17 schemas, pool health checks and the same mock provider. Compare values within each row because host load varied between cases. Times are milliseconds.

| Tokens | Target | Mode | Settlement query p50 | Settlement p50 | Response p50 | Response p95 | First text p50 | Requests/s |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Direct | JSON | 8.14 → 6.17 | 14.52 → 11.16 | 50.87 → 48.84 | 83.15 → 72.21 | — | 64.46 → 70.42 |
| 1 | Direct | Stream | 5.13 → 4.06 | 9.41 → 7.34 | 34.98 → 31.69 | 53.00 → 51.96 | 24.33 → 23.90 | 89.79 → 98.32 |
| 1 | Alias | JSON | 4.96 → 4.09 | 9.78 → 7.95 | 45.70 → 44.32 | 61.43 → 61.30 | — | 77.08 → 79.38 |
| 1 | Alias | Stream | 4.68 → 3.79 | 9.22 → 7.51 | 42.07 → 40.39 | 53.50 → 57.12 | 31.74 → 32.56 | 85.04 → 85.17 |
| 4 | Direct | JSON | 4.54 → 3.40 | 8.17 → 6.56 | 28.85 → 27.52 | 39.72 → 37.35 | — | 115.18 → 123.34 |
| 4 | Direct | Stream | 4.40 → 3.57 | 8.30 → 6.66 | 29.95 → 28.93 | 45.82 → 38.96 | 20.21 → 21.46 | 104.01 → 111.44 |
| 4 | Alias | JSON | 4.55 → 3.29 | 8.45 → 6.34 | 37.55 → 35.63 | 50.86 → 45.34 | — | 93.10 → 100.27 |
| 4 | Alias | Stream | 4.59 → 3.56 | 8.95 → 6.61 | 38.67 → 37.46 | 50.20 → 48.32 | 29.07 → 29.72 | 90.52 → 95.76 |

Median settlement and response times fell in all eight cases. Shared-token alias streaming had a higher response p95 and nearly unchanged throughput. These results exclude external inference.

### PostgreSQL connection health checks

The pool tracks a separate 100 ms deadline for each physical connection. Reusing a connection does not extend the deadline. In that window, a zero-time socket check lets a quiet connection skip the SQL ping. Pending input, an unreadable file descriptor or an expired deadline requires a full driver ping. Closed or broken connections trigger pool invalidation and replacement before checkout.

A quiet socket cannot prove the server is reachable. A silent network failure during the window can reach the first application statement. The gateway does not replay writes. The pool tests terminate a PostgreSQL backend during the window and after expiry, then verify that the first application query succeeds on a replacement connection.

The paired comparison against `9d513ab` used 200 timed uncached `hi` requests per case per version after five warm-ups. Versions alternated every four requests with order reversed each round. Both used CPUs 2–5, separate PostgreSQL 17 schemas and the same mock provider. Health queries count driver pings across the pool during each case. Checkout columns are medians and all times are milliseconds.

| Callers | Tokens | Target | Mode | Health queries | Admission checkout | Settlement checkout | Response p50 | Response p95 | First text p50 | Requests/s |
| ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | Direct | JSON | 602 → 33 | 0.76 → 0.23 | 0.78 → 0.20 | 12.95 → 11.78 | 20.50 → 17.29 | — | 71.00 → 79.85 |
| 1 | 1 | Direct | Stream | 602 → 34 | 0.76 → 0.22 | 0.75 → 0.22 | 13.05 → 12.35 | 17.06 → 15.77 | 8.66 → 8.20 | 74.55 → 79.19 |
| 1 | 1 | Alias | JSON | 802 → 31 | 0.54 → 0.17 | 0.56 → 0.17 | 13.87 → 12.45 | 19.16 → 16.75 | — | 68.64 → 77.01 |
| 1 | 1 | Alias | Stream | 802 → 39 | 0.54 → 0.17 | 0.56 → 0.17 | 13.87 → 13.10 | 18.22 → 16.78 | 10.00 → 9.43 | 69.17 → 73.81 |
| 4 | 1 | Direct | JSON | 597 → 88 | 1.53 → 0.30 | 1.01 → 0.17 | 22.82 → 20.79 | 28.40 → 26.25 | — | 150.80 → 160.51 |
| 4 | 1 | Direct | Stream | 602 → 96 | 1.50 → 0.20 | 1.10 → 0.19 | 22.51 → 21.26 | 29.64 → 30.41 | 17.57 → 15.97 | 140.54 → 146.55 |
| 4 | 1 | Alias | JSON | 673 → 100 | 1.65 → 0.28 | 1.07 → 0.17 | 29.82 → 27.88 | 36.00 → 33.95 | — | 119.18 → 127.44 |
| 4 | 1 | Alias | Stream | 681 → 100 | 1.38 → 0.20 | 1.18 → 0.17 | 28.82 → 27.89 | 32.75 → 33.67 | 23.52 → 22.48 | 123.62 → 128.10 |
| 4 | 4 | Direct | JSON | 597 → 93 | 1.66 → 0.29 | 1.13 → 0.18 | 23.55 → 21.88 | 29.70 → 31.76 | — | 144.91 → 154.26 |
| 4 | 4 | Direct | Stream | 602 → 92 | 1.55 → 0.19 | 1.20 → 0.17 | 22.57 → 20.41 | 31.26 → 35.69 | 17.52 → 16.02 | 142.00 → 152.78 |
| 4 | 4 | Alias | JSON | 674 → 100 | 1.67 → 0.28 | 1.21 → 0.17 | 30.26 → 29.29 | 36.92 → 37.45 | — | 119.20 → 122.44 |
| 4 | 4 | Alias | Stream | 685 → 100 | 1.81 → 0.24 | 1.36 → 0.18 | 32.48 → 29.23 | 43.19 → 40.52 | 26.22 → 23.98 | 110.59 → 120.21 |

Health queries fell from 7,919 to 906 across the 12 paired cases. Median response time improved in all 12. Five concurrent cases had higher p95 latency, with the largest increase in direct streaming with four tokens. The profile excludes external inference.

### Direct requests during provider catalog refresh

A local comparison against `ee36709` used PostgreSQL 17, an ASGI client and an Anthropic Messages mock with a 363 ms delay on catalog reads. Each version processed one warm-up and six groups each of one and four uncached `hi` requests. The harness expired the catalog one second before each group and waited for any background work before the next group. Both versions issued 13 catalog reads and 31 generation requests. Median response time fell from 464.90 to 99.66 ms for one caller and from 582.37 to 195.32 ms for four. These figures isolate a simulated catalog delay with immediate generation. Cold starts still wait for discovery.

### Async request path

Three runs per mode used a fresh PostgreSQL 18 instance per run and 200 timed requests per case. The table shows the median of the three run-level p95 measurements for the validated route. This measures inline requests. Background jobs also wait for queue capacity.

| Mode | One caller p95 | Four callers p95 | Four callers range of p95 |
| --- | ---: | ---: | ---: |
| In-app monitoring | 18.11 ms | 40.91 ms | 39.30–48.82 ms |
| Monitoring and 100% trace export | 17.97 ms | 45.10 ms | 42.27–46.31 ms |
| Monitoring with collector offline | 17.82 ms | 41.08 ms | 40.89–41.56 ms |

All nine runs stayed below 25 ms at one caller and 50 ms at four. Each reconciled 618 admissions, 6,180 reported tokens and zero active leases. These measurements describe this synthetic workload on the development host. The historical runs below used a different database lifecycle. Repeat the profile on the target hardware before setting production limits.

A separate run with 120 timed requests per case and a 1,000-request soak reconciled 1,378 admissions, 13,780 reported tokens and zero outstanding leases. Traced Python allocations ended at 199,992 bytes and peaked at 1,005,551 bytes. These numbers exclude native memory, child processes and the database. The request list returned 26 rows, including the lookahead row, in 0.36 ms.

With the synthetic public catalog enabled, 250 timed requests per case measured validated p95/p99 of 21.64/26.02 ms for one caller and 47.12/74.48 ms for four callers. This run exercised reference lookups against a 20,000-entry background catalog with a mocked provider.

### Earlier monitoring measurements

On 19 December 2026 we interleaved four runs of each mode against the same disposable PostgreSQL 18 instance. Each run had 200 timed requests per case. The table shows the median of the four run-level p95 measurements for the validated route. The reference is the previous build at `972db47`. All three monitoring modes include the admission and database round-trip changes, so the difference from the reference measures the combined change.

| Mode | One caller p95 | Four callers p95 | Four callers range of p95 |
| --- | ---: | ---: | ---: |
| Reference | 28.75 ms | 72.63 ms | 65.14–85.01 ms |
| In-app monitoring | 20.29 ms | 64.04 ms | 61.41–66.34 ms |
| Monitoring and 100% trace export | 21.83 ms | 66.96 ms | 65.66–68.00 ms |
| Monitoring with collector offline | 21.62 ms | 67.85 ms | 64.63–130.29 ms |

Each run reconciled 618 admitted jobs, 6,180 reported tokens and zero active leases. All three modes met the target of at most 5% added median p95 versus the previous build. **Four callers still exceeded 50 ms**, and one collector outage run reached 130.29 ms. The sample cannot attribute that spike to the collector. The export modes also enable the private database sampler. A separate local soak with 1,000 additional calls reconciled 1,378 jobs, 13,780 tokens and zero active leases. Traced Python allocations were 209,784 bytes at the end and peaked at 1,004,666 bytes.

The profiler also runs PostgreSQL `EXPLAIN ANALYZE` on the actual request list. It reports the indexes selected, row count and execution time. A 618-job single-workspace fixture used `ix_requests_created` and the token lookup index and returned 26 rows in 0.39 ms, including the lookahead for the next page. Query plans depend on the distribution of workspaces and filters.

### Earlier reliability measurements

Historical before/after measurements with 120 timed requests per case, in milliseconds. The baseline used the same fixture before the reliability changes.

| Request | Callers | SQL before → after | p50 before → after | p95 before → after | p99 before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Route preflight | 1 | 2 → 2 | 12.70 → 4.48 | 18.10 → 9.93 | 19.27 → 10.99 |
| Pool | 1 | 17 → 7 | 24.70 → 12.78 | 37.69 → 20.32 | 39.67 → 23.09 |
| Validated route | 1 | 19 → 8 | 33.96 → 14.43 | 43.49 → 23.86 | 47.85 → 25.56 |
| Validated route | 4 | 19.05 → 8 | 112.98 → 50.31 | 148.49 → 62.44 | 190.73 → 72.94 |

SQL counts are SQLAlchemy cursor executions per timed request, excluding transaction control. Occasional metadata refreshes raise the average above the warm statement budget. The PostgreSQL test fixture uses isolated schemas and omits production pool health pings. Database timings include lock waits. Four simultaneous requests in one workspace contend over admission and settlement. The warm target of p95 below 50 ms and p99 below 100 ms was met for a single caller. **Four callers missed the p95 target.** Repeat under deployment load before sizing capacity. Latency varies with host load and cache expiry.

The 1,000-request soak plus timed generations and warmups reconciled 1,378 journal entries and 13,780 reported tokens with zero active leases. Traced live Python allocations rose from 138,204 bytes at 250 requests to 174,315 at 1,000. Peak traced allocations were 1,041,911 bytes. These readings include bounded rolling request histories. They exclude native allocations, model workers and the database. Use a longer steady-state test and process RSS before drawing conclusions about memory limits.

With the synthetic public catalog enabled, 250 timed requests per case produced validated p95/p99 of 26.01/28.84 ms for one caller and 74.89/92.13 ms for four. Four callers again missed the p95 target. The p99 result is sensitive to contention. Earlier runs before preparing the authorization and quota reads reached 112.20 ms and, before combining the last accounting writes, 156.89 ms. The public catalog run with 3,000 additional requests reconciled 3,768 journal entries, 37,680 tokens and zero active leases. Traced live allocations reached 189,325 bytes with a peak of 1,119,624. Both profiles used immediate synthetic responses. No model-quality or production latency conclusions follow from these timings.

## Async execution and recovery

The runtime uses [SQLAlchemy asyncio](https://docs.sqlalchemy.org/en/21/orm/extensions/asyncio.html) with the PostgreSQL psycopg driver and one async session per transaction. Alembic runs its migration callbacks through the async connection. Inference does not retain a SQL transaction during provider calls, credential refreshes or waits for client input. The separate metadata process uses a session-level advisory lock on an autocommit connection. Its tables remain available while it fetches public feeds.

Credential rotation claims the connection for 30 seconds, releases the transaction, then verifies ownership and the saved credential before publishing the replacement. Identical classifier cache misses coalesce. Independent keys and workspace builds can proceed in parallel. Quota refreshes share an account lock. Only the reset-credit decision needs the pool's reset lock. Local file operations and CPU-heavy transforms use separate bounded workers. Codex's diagnostic SQLite maintenance runs in isolated Node worker threads.

Large provider responses use two additional JSON slots. At 2 MiB and above the codec runs in [separate interpreters](https://docs.python.org/3/library/concurrent.futures.html#interpreterpoolexecutor) on Python 3.14, including the container image. Python 3.12 and 3.13 use AnyIO worker processes. Isolation adds serialization time and memory overhead to large responses so that ordinary traffic can continue. Provider JSON decoding limits nesting to 128 containers.

For [background inference](api-v1.md#background-inference), a committed row is the queue entry. The runner uses bounded consumers in the same supervisor as live requests. A 45-second lease is renewed every five seconds. Cancellation and delivery use the same row lock and a per-claim ticket. If a worker dies after claiming a job, cleanup marks abandoned work interrupted and never resubmits it automatically. An explicit restart queues a separate job under the current permissions. Cleanup erases expired responses and removes encrypted inputs with job history. The request journal retains its own admission deadlines and usage rules. Interruption cannot establish that a provider did no billable work.

Two synthetic burst checks submitted 80 requests with 40 distinct keys to a workspace limited to 40 pending jobs. In each run, two consumers sharing PostgreSQL returned 40 distinct validated results from exactly 40 upstream calls. The budgeted token serialized dispatch. With the budget removed, jobs could run concurrently. An independent container restart check interrupted one in-flight provider call. The waiting job resumed, the interrupted claim expired, and four jobs produced exactly four upstream calls across the restart.

## Upgrading a self-hosted installation

1. Record the old image digest, application version and installed schema. Drain callers, wait for in-flight work and pause Compose Watch before a planned upgrade. Reject a rollout if the candidate fails any integrity or isolation check.
2. Back up PostgreSQL, persistent account homes (`/var/lib/codex`) and deployment secrets together. Preserve the original `CREDENTIAL_ENCRYPTION_KEY` separately from the database. Protect home snapshots as credentials. Check that the backup restores on an isolated instance. A PostgreSQL dump alone cannot restore device logins.
3. Use the same candidate image for `migrate`, `worker` and `router`. In Compose, start PostgreSQL first. The one-shot migration runs under a PostgreSQL advisory transaction lock and must exit zero before either process serves traffic. Keep existing volumes. A plain container restart skips the migration dependency.

```sh
docker compose build router
docker compose up -d --wait postgres
docker compose up -d --force-recreate migrate worker router
docker compose ps -a
docker compose logs --tail=50 migrate router worker
docker compose exec -T postgres sh -ec 'psql -U "$PGUSER" -d "$PGDATABASE" -Atqc "SELECT version_num FROM alembic_version"'
docker compose exec -T router curl -fsS http://127.0.0.1:4502/readyz
```

4. Check that `migrate` exited 0, `router` is healthy and the worker logged `Metadata worker ready`. An unauthenticated request to `/v1/models` should return 401. With an isolated application credential, confirm scoped discovery and run preflight before re-enabling queues. Never use the issuance of an HTTP 200 alone to decide whether preflight succeeded.
5. For Kubernetes, pin all three images to the tested digest and use the migration init container. Keep one supervisor per set of Codex homes. The manifest uses `Recreate`. PostgreSQL coordinates request capacity across processes, while each account home has one writer. Ensure the termination grace period allows the ten-second HTTP drain and worker cleanup.
6. On failure, stop sending jobs and keep the old volumes. If the old image cannot read the new schema, restore the matching database, encryption key and home snapshot into an isolated deployment with the previous image. Verify schema, access and preflight before switching traffic back. Restoring older state may restore revoked credentials or lose recent usage and duplicate markers. Reconcile it against the caller's job ledger before resuming. Avoid dropping journal tables for rollback.

### Moving Compose data from PostgreSQL 18 to 19

Compose now runs PostgreSQL 19, which will not start on a volume that still has a PostgreSQL 18 cluster in place. Before updating the checkout, dump the database from the running PostgreSQL 18 service and stop the stack:

```sh
docker compose stop router worker
docker compose exec -T postgres sh -ec 'pg_dump -U postgres -Fc "$PGDATABASE"' > ai-gateway.dump
docker compose stop postgres
```

Protect the dump like the database itself. After updating the checkout, set the old cluster aside, restore the dump and start the stack:

```sh
docker compose run --rm --no-deps --entrypoint sh postgres -ec 'mkdir /var/lib/postgresql/backup && mv /var/lib/postgresql/18 /var/lib/postgresql/backup/18'
docker compose up -d --wait postgres
docker compose exec -T postgres sh -ec 'pg_restore -U postgres -d "$PGDATABASE" --exit-on-error --single-transaction' < ai-gateway.dump
docker compose up -d --build
```

To return to PostgreSQL 18, stop PostgreSQL, move `19` into `backup`, move `backup/18` back to `18`, and start the previous checkout. Changes made on PostgreSQL 19 are not carried back. Delete `backup` only after checking the restored installation.

## Diagnosing failures

Use `docker compose logs -f router worker`. Match `event=request` and `event=dispatch` by `id`, then correlate an admitted request with its trace ID. The HTTP status for a stream can remain 200 after an in-band failure. Inspect the terminal event and history. Logs use route templates and call roles. Use [Monitoring](monitoring.md) to inspect the selected connection and model in your workspace. Keep access restricted and never paste credentials, browser cookies, bearer headers, prompts or upstream error bodies into a ticket.

| Symptom | Operator checks |
| --- | --- |
| `Waiting for PostgreSQL` at startup | Verify host, port, role, password and network from the services. The router and metadata worker retry transient connection failures with backoff capped at 30 seconds. A migration mismatch stops startup. Check `migrate` before restarting. |
| Worker shows `Created` after a Watch rebuild | Check `docker compose logs migrate` and correct any migration failure. Confirm `migrate` exits with code 0 and both application services start. If Watch stopped, run `docker compose up --build --watch` again. Keep the existing volumes. |
| Readiness fails | Check internal port 4502. `/livez` only checks the running listener. `/readyz` requires the current schema, a non-draining process and at least one ready local worker if accounts are configured. Neither endpoint sends an inference. Remote provider health is separate. |
| Database unavailable during inference | Stop queue retries. A 503 may follow a paid dispatch. Verify the transaction and current trace before resubmission. The router never blindly reruns a commit with an ambiguous outcome. Unknown usage can keep a budget reservation pending. |
| A job appears stuck after a crash | Capacity expires at the request deadline plus a minute, using a one-hour default deadline. The cleanup worker marks abandoned pending traces interrupted after a further grace period. Keep it running even when public sync is off. The budget gate is separate and may last through the UTC budget period. |
| `provider_busy`, `alias_busy` or `project_limit` | Check concurrency and recent admissions. An active stream holds capacity. Preserve backpressure in the application queue. Inspect `Retry-After` before scheduling a later attempt. |
| `quota_unavailable` or `token_budget_exhausted` | Check connection usage, quota freshness, reserve policy and the token's UTC window. Provider reset time, router token resets and project rate windows are independent. |
| `model_catalog_unavailable` or `provider_cooling_down` | Check the affected connection's authorized catalog, server-side endpoint settings and credentials. Check [circuit state and recovery](monitoring.md#investigate-failover) for the affected model or connection. Respect the returned `Retry-After` delay. Do not relax destination controls to recover. |
| `output_validation_failed` | Inspect the validation reason, chosen model and retries. Run preflight with the same schema. Compare against an explicit baseline and retain application-level checks. The rejected answer is unavailable by design. |
| `workspace_changed` or missing history | Reload the alias and check the token's current policy. History is scoped to its credential, workspace revision and grants. Revocation removes the token's history. Keep a separate application job ledger. |
