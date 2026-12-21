# Monitoring AI Gateway

Open [Activity](http://localhost:4501/account/activity) or [Logs](http://localhost:4501/account/logs) to review all of your workspaces together. Use the workspace filter to narrow the account view. Enter a workspace for **Overview** and **Logs** scoped to that workspace. The router, PostgreSQL and the existing metadata worker supply the data. No external service or new credential is required. The operator integrations below are optional and disabled by default.

Account **Activity** and workspace **Overview** compare periods, rank models and tokens, and break down usage over time. The report counts a request once against the final answer model. Dispatched calls contribute their own reported usage, including failed attempts and classification. Estimated USD covers only priced calls. Missing prices and subscription usage are not evidence of zero cost. Token counts depend on what each provider reports. Compare periods with similar reporting coverage. Identical model IDs can span workspaces. Token rows retain the issuing workspace.

**Logs** shows individual requests or provider calls. Open a row for timings, the routing timeline and a copy of the recorded metadata. The raw JSON view uses the same sanitized fields as the detail page. Prompts, responses, uploaded files, API keys and provider credentials are excluded.

Reports update automatically. The newest log page and open pending traces poll every five seconds. Older pages and finished traces poll every 30 seconds. Activity and Overview poll every ten seconds for the last hour or 24 hours and every 30 seconds for longer periods. Hidden tabs pause and refresh when visible again. A transient error slows polling to at most one attempt every 30 seconds.

## Follow a request

1. Save the response headers `X-Request-ID` and, when present, `X-AI-Trace-ID` alongside your application's own job ID. The router generates both. A caller-supplied request ID never determines either value.
2. Paste the 32-character trace ID into **Logs**. The request page shows the target, policy version and fingerprint, rollout variant, account, model, effort, decision cache, call sequence, checks, usage, outcome, HTTP status and application feedback. An application can use the [feedback contract](api-v1.md) to record its own acceptance decision.
3. For a 16-character request ID, search the retained history. If there was no admission, use the ID in the operator log. Authentication errors, invalid input, throttling, duplicate submissions and capacity refusals before admission never create a workspace execution.
4. **Logs** starts with the newest requests. Filter by target, provider account, model, API token, variant, policy ID, workspace revision, outcome, feedback, validation, streaming, duration or reason. **Recovered** narrows completed jobs to those with a retry. Token filters use opaque IDs. Connection and model searches include auxiliary calls and discarded attempts. Selecting both matches a single call. Older pages use the last row as a cursor. Start again at **Newest** if its token was deleted or the record expired.

Response status, terminal outcome, router delivery and caller acceptance are distinct. A stream can begin with HTTP 200 and fail before its terminal event. A router write confirms the final ASGI send, including the completion marker for a successful stream. The router cannot confirm the client received those bytes. Application feedback can reject a structurally valid answer.

For each HTTP call, compare `provider_status` with the router's `status`. A provider can return 200 with unusable data, or require a client upgrade with 426. Both cases can result in a router 502. The recorded provider status comes from HTTP response headers. It can be absent on older traces, on connection failures and for Codex WebSocket turns. The router keeps raw provider error messages out of traces and logs.

For direct OpenAI failures, the trace can show the provider request ID, a recognized error code and the rejected parameter. Use the provider request ID for support and the router trace ID for local investigation. See [error details and retry decisions](api-v1.md#errors-and-retry-decisions). When available, `generated_images` counts the images returned by a call, including Codex and direct OpenAI image generation.

For example, suppose a classifier reports 120 tokens. A first model uses 1,400 tokens but violates the requested schema. A second model passes with 2,100 tokens. The details page shows three calls, two attempts, one recovery and 3,620 reported tokens. The answer's own usage is 2,100. The app can still reject the answer for missing evidence. The timeline and reason codes are sufficient to investigate without retaining the response.

## Investigate failover

Open **Aliases → Activity** for the current policy and follow the trace to inspect each attempt. A request may start on a fallback because the primary was unavailable or because the conversation stayed on a previous fallback. These skips do not count as failed provider calls.

| Measure | What it counts |
| --- | --- |
| Primary failure rate | Requests with a provider failure on the first dispatched primary call divided by requests that tried a primary. |
| Requests using a fallback | Requests that dispatched to a fallback, including pinned conversations and routes that skipped an unavailable primary. |
| Successful failovers | Completed requests divided by requests that dispatched another answer call after a provider failure. Validation retries alone do not count. |
| Kept on fallback | Requests that reused an eligible session pin. |
| Average time before switching | Time spent on failed attempts and reselection, summed per request and averaged over requests that switched. |
| Cost of failed attempts | Usage-based cost of the failed calls preceding a switch. Unknown if any of these charges cannot be estimated. |

JSON traces expose `routing.failover` and per-attempt `failure`, `retry_reason`, `fallback` and `session_affinity` fields. Reason counts include skipped targets and failed calls. No raw provider message or session ID appears in these fields.

Open the affected account's **Connection health** to see failures, cooldowns and credential issues. Closed circuits accept requests. Open circuits skip the affected model or connection. A half-open circuit admits a limited number of real requests to test recovery. Workers coordinate these probes through PostgreSQL. No background inference is sent. Authentication and access errors flag the account without opening a circuit. Check credentials or access before retrying.

## Read the numbers

Select the last hour, 24 hours, 7 days or 30 days. Reports exclude evaluation jobs by default. Open a link with `mode=evaluation` to view only evaluation jobs. Select **Exit evaluations** to return. Classifier and evaluator calls within an ordinary job stay with that job.

The following definitions cover the reports and the additional metrics available through `GET /api/workspace/monitoring`.

| Measure | Meaning |
| --- | --- |
| Finished | Admitted jobs with a terminal outcome, counted once by start time. Pending jobs appear separately. Deadlines are included in failures on the summary line. Cancellation and restart interruption have their own counts. |
| Delivered | Successful final router writes divided by finished jobs. Missing write observations are called out explicitly. Post-response observations may take a moment to appear. |
| Recovered | A completed job with at least one additional dispatched answer attempt. A skipped candidate costs no call. |
| Acceptance and feedback | Accepted divided by rated completions, and rated divided by completions. A replacement rating supersedes the previous one. Unrated deliveries remain unrated. |
| Structured output | Valid, invalid and unchecked structured attempts. Final checks refer to the last answer of completed jobs. Earlier failures remain visible. |
| Time | Approximate p50, p95 and p99 from merged millisecond histograms. Round-up error is at most 1.6% for the integer samples. The overview p95 uses completed jobs. The breakdown includes other outcomes and sample counts. Phase times can overlap. A database query includes execution and possible waiting, so it cannot identify a lock wait by itself. |
| Output timing | Provider first token starts at dispatch when a token is observed. Client first output starts at arrival and includes buffering. Unobserved values stay unknown. |
| Consumption | Counts reported usage from all dispatched calls including discarded answers, classification and evaluation. Cached input and reasoning may already be included in token counts. A missing report marks the job incomplete. The decision cache ratio uses only cache hits and misses. |
| Per accepted answer | All cohort consumption divided by accepted answers. Requires at least one acceptance, ratings on all completions and complete usage. USD also requires known prices for all jobs. Charges on subscriptions stay unknown. Usage estimates can differ from invoices. |
| Capacity | Latest observed quota, active slots, credits, reset times and project limits. Subscription checks come from the account cache, HTTP limits from provider headers. Observations older than five minutes are stale. Absence of data gives no assurance of capacity. |

The workspace monitoring API returns the snapshot time. Previous-period comparisons require an equal period within retained history and activity in that period. A new workspace marks a partial current period. The 30-day view has no earlier full period. Connection rows group by the last recorded answer connection. A drill-down can also show earlier calls on that connection.

Acceptance warnings require at least 20 ratings and 80% feedback coverage in both windows. Schema warnings require at least 20 checked attempts in both windows. A warning requires non-overlapping confidence intervals in the adverse direction. Use log filters to compare like policies, versions and traffic before acting. Alerts never change routes.

### Background jobs

The monitoring API includes pending work for the signed-in workspace across all its tokens. Queued jobs have no inference trace until admission. The request list shows queue wait separately from execution duration. On a background trace, **Saved** means the router committed a response for retrieval. It does not establish that the caller downloaded or accepted the answer. Use application feedback for that decision. Queued, cancelled before admission and expired before admission jobs do not contribute to the execution success rate.

## History and privacy

Browser reports require a signed-in account. The account endpoints accept an optional `workspace_id` filter. The workspace endpoints require `X-Workspace-ID`. The router checks ownership for every read, including pagination and direct trace links.

| Account GET path | Workspace GET path | Result |
| --- | --- | --- |
| `/api/account/activity` | `/api/workspace/activity` | Current and previous usage, trends and rankings |
| `/api/account/costs` | `/api/workspace/costs` | [Spend, coverage, trends and comparisons](costs.md) |
| `/api/account/costs/calls` | `/api/workspace/costs/calls` | Filtered provider charges |
| `/api/account/costs/export` | `/api/workspace/costs/export` | CSV of retained calls |
| `/api/account/costs/budgets` | `/api/workspace/costs/budgets` | Spending policies, balances, reservations and reset times |
| `/api/account/logs` | `/api/workspace/logs` | Filtered requests with calls and next cursor |
| `/api/account/logs/{trace_id}` | `/api/workspace/logs/{trace_id}` | One execution with timings and calls |
| — | `/api/workspace/monitoring` | Workspace comparisons, warnings and capacity |

API tokens cannot access these endpoints. `GET /v1/traces` continues to expose the latest 50 traces within the current credential and permission scope. Session pages use fixed static exports, no-store responses and a no-referrer policy. Share IDs only with people authorized to see the request.

The [background jobs API](api-v1.md#background-inference) stores temporary encrypted content separately from monitoring. Monitoring endpoints and operator metrics never expose that content. Opening a successful job in the signed-in workspace automatically loads the saved result, including the visible conversation and generated files, until expiry or erasure. The Jobs table and status events contain metadata only. A follow-up creates a separately retained job and copies conversation context into its encrypted input. Migration 018 retains encrypted job inputs for manual restart through the 24-hour history window. Each restarted job gets its own trace when admitted. Migration 017 adds a nullable provider HTTP status to failed job records. Previous failures retain their original router status only. Treat PostgreSQL backups and the encryption key accordingly.

Migration 012 adds private timing and delivery columns, an owner/time/ID index, hourly summaries and worker progress. Existing rows can lack timings, a request ID, connection or delivery evidence. The worker backfills from retained rows. It summarizes closed hours only, skipping hours with pending jobs. Feedback, settlement, recovery and deletion invalidate affected summaries transactionally. A consistent PostgreSQL snapshot reads each hour from one source. Missing or invalidated summaries and partial hours come from the journal. The five-minute trend reads raw rows. Summaries expire inside the same 30-day boundary. A deleted token removes its journal rows and invalidates their summaries. No extra copy of prompts, answers, schemas, request headers, OAuth data or decision text is needed for monitoring.

## Configure operator access

Leave these variables empty for local-only history. Settings come from the deployment environment. Update the private `.env` and recreate services after changing them. Restart Compose Watch to pick up the new environment.

| Setting | Default | Use |
| --- | --- | --- |
| `LOG_FORMAT` | `text` | Set `json` for structured router and worker log events. `LOG_LEVEL` controls verbosity. |
| `METRICS_TOKEN` | Empty | A separate bearer secret of at least 32 printable non-space ASCII characters enables the private scrape endpoint. Generate a new one with `openssl rand -hex 32`. |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | Empty | Full OTLP/HTTP JSON trace URL such as `http://collector:4318/v1/traces`. Use a trusted private destination or HTTPS. Credentials, query parameters, fragments and redirects are disallowed. |
| `OTEL_TRACES_SAMPLER_ARG` | `0.1` | Fraction from 0 to 1 sampled by generated trace ID when export is configured. This never samples the accounting journal. |

The numeric metrics endpoint is `GET /metrics` on the **private health listener, port 4502**. A missing token disables the route. A wrong or repeated Authorization header returns 401. Port 4502 stays off Compose host ports and the Kubernetes Service. Restrict private network access to trusted workloads. For Kubernetes, scrape the named health port on each router Pod over a restricted network. For Compose, use a monitoring client attached to the application network. The standard deployment already probes `/readyz`. Run an independent health check if that probe is removed. The readiness gauge reflects the last check.

When upgrading, update the scrape job, alert rules and Grafana dashboard together. The bundled scrape job and OpenTelemetry service use `ai-gateway`. Application metrics use the prefix `ai_gateway_`, and gateway spans use `ai_gateway.`. Custom dashboards and alert receivers that match service names, metric names or alert names need the same changes. Previously collected data retains its original names.

To inspect the private endpoint from the router container without printing the secret, use a shell that reads it inside the container.

```sh
docker compose exec -T router sh -ec '
  test -n "$METRICS_TOKEN"
  curl -fsS -H "Authorization: Bearer $METRICS_TOKEN" http://127.0.0.1:4502/metrics
'
```

Match the [Prometheus example](../deploy/monitoring/prometheus.yml) to your private target and mount a file containing **only** the metrics token at `/run/secrets/ai-gateway-metrics` on the scrape client. Mount [alerts.yml](../deploy/monitoring/alerts.yml) alongside its configuration. Import [grafana.json](../deploy/monitoring/grafana.json) into Grafana and select your Prometheus data source. These examples are excluded from the default deployment. Validate them locally with `bash scripts/check-monitoring.sh` using `jq` and `promtool`.

Process metrics reset on restart. Use rates for counters, aggregate histogram buckets before quantiles and avoid summing database-wide gauges across replicas. Counters for active sockets, accepted sessions and confirmed turn events are separate. Native socket content and unconfirmed turns never become successful chat jobs. Scrapes read memory. Background probes sample PostgreSQL every 15 seconds when metrics are enabled. Feed age is divided by the configured refresh interval, with disabled feeds omitted.

The versioned export adapter creates a root span and phase and call spans. The allowlist includes generated identifiers, timing, outcome status, call role, operation and reported input/output counts. It excludes workspace, model and connection names, secrets, URLs, SQL and all conversation content. The collector must accept OTLP/HTTP JSON. A local collector can forward to authenticated destinations. No external monitoring request occurs by default. Separate queues hold up to 1,024 pending delivery records and 128 sampled traces per process, in batches of at most 64. An unavailable sink can lose observations. It cannot cause a model retry or roll back settlement. Monitor drops and rejected spans. Apply your own retention and access controls to logs and any exported telemetry.

## Operator runbook

### Readiness

After two minutes of failed readiness, missing targets or failed scrapes, check private reachability, token configuration, `/livez`, `/readyz`, migration status and `ai_gateway_database_up`. A 401 on metrics usually means the scrape secret differs. If the listener is unreachable, use an independent probe from the caller's network. Inspect account worker startup when the database is current but readiness still fails. No health check submits a model call.

### Inference errors

The example alerts on sustained 5xx rates above 5% across at least 100 chat or decision requests in ten minutes. Group failures by operation, rejection family, provider call status and job outcome. Inspect stream failures separately because HTTP can remain 200. Correlate the request ID in `docker compose logs router`. Use the workspace trace when available. The local project rate limit counts incoming attempts, including a request rejected by a later admission check. The durable token and lease totals count admitted work. Verify upstream quota and credentials before allowing another paid attempt.

### Worker and leases

Check `docker compose logs worker`, database connectivity, schema version, cleanup time and worker heartbeat. Overdue leases are more than 60 seconds past expiry. The worker records interrupted jobs and retires leases. Leave reservations intact until usage is reconciled. Missing hourly summaries fall back to raw journal reads.

### Public catalogs

Check worker connectivity, upstream response status, the configured feed schedule and recent successful refreshes. The example warns after two missed intervals. Inspect `ai_gateway_feed_age_ratio` by `feed` for OpenRouter, genai-prices, LiteLLM, models.dev, llm-prices and each Portkey file. A ratio of 1 means the refresh interval elapsed. Compare `METADATA_PRICE_SECONDS` on the worker and router if prices appear stale. Leave intentionally disabled public sync disabled. Avoid sending private model names or connection URLs to a public feed.

### Database connections

Compare in-use and idle connections, checkout time, admission and settlement query durations, and PostgreSQL wait evidence. High checkout time with little query time suggests pool pressure. Check replica counts and PostgreSQL capacity before increasing connection limits. Keep owner and token locks in place.

The router reserves a separate pool of up to four PostgreSQL connections for delivery batches, inventory, queue claims, heartbeat and metrics. Live and queued inference use the primary pool of up to 15 connections. Budget separately for the metadata worker, migrations and any other services. Compare `ai_gateway_database_connections` and `ai_gateway_background_database_connections` by state. Timings for `authorization_query` and `settlement_query` include the query and any lock wait.

### Event loop delay

A monotonic probe wakes every 100 ms while private metrics are enabled. The alert checks p95 scheduling delay over five minutes and fires after five sustained minutes above 10 ms. Check host CPU saturation alongside `ai_gateway_offload_tasks` for CPU, JSON and file slots in use or waiting. Compare these with the `oauth_refresh`, `quota_refresh`, `pool_selection`, `ranking` and `validation` phases. Several phases can overlap. A slow remote service can produce a long phase even with a responsive event loop.

### Inference queue

* `ai_gateway_queue_jobs` and `ai_gateway_queue_oldest_seconds` describe PostgreSQL state across workspaces. When multiple processes share a database, take the maximum across their samples. An overdue job is also counted under running or cancelling.
* `ai_gateway_queue_slots` is process-local. `ai_gateway_queue_wait_seconds` measures submission to claim, including time waiting for a safe capacity retry. A job can be claimed more than once before admission. Use `ai_gateway_queue_events_total` to distinguish claims, reschedules, submissions, duplicate submissions and worker outcomes. Use the execution journal for accounting.
* A stale `ai_gateway_queue_poll_timestamp_seconds` or an overdue heartbeat calls for checking PostgreSQL connectivity, background pool pressure and router logs. If polling is healthy but oldest wait exceeds two minutes, compare slots in use, project capacity and provider limits. Raising worker concurrency cannot override a token or project limit.
* A job without a heartbeat for 45 seconds becomes interrupted during cleanup. The router will not replay it. Reconcile the token-scoped status and trace before deciding on another generation. Use `ai_gateway_background_errors_total` to locate the failing task.
* HTTP metrics distinguish the resource requests (`queue`) from internal dispatch (`job_execution`). Count admitted executions once via `ai_gateway_jobs_total`. A GET poll or status stream never counts as a generation.

### Missing observations

Check `ai_gateway_telemetry_dropped_total` by sink. Console drops indicate a blocked log sink. The bounded logger discards excess records to keep inference responsive. Delivery drops leave final write state unknown. OTLP drops or rejected spans point to collector reachability, endpoint, response format or backpressure. Lower the trace fraction or disable the endpoint during a prolonged outage. Check the journal for charged work before considering a retry.

### Reset decisions

Review subscription windows, eligible accounts, remaining credits and recent attempts. A denied gate or reservation protects an existing limit. An ambiguous reset consumes the daily allowance. Confirm provider state before taking action. Never replay a reset solely because its response was lost.
