# Operator runbook

## Readiness

After two minutes of failed readiness, missing targets or failed scrapes, check private reachability, token configuration, `/livez`, `/readyz`, migration status and `ai_gateway_database_up`. A 401 on metrics usually means the scrape secret differs. If the listener is unreachable, use an independent probe from the caller's network. Inspect account worker startup when the database is current but readiness still fails. No health check submits a model call.

## Inference errors

The example alerts on sustained 5xx rates above 5% across at least 100 chat or decision requests in ten minutes. Group failures by operation, rejection family, provider call status and job outcome. Inspect stream failures separately because HTTP can remain 200. Correlate the request ID in `docker compose logs router`. Use the workspace trace when available. The local project rate limit counts incoming attempts, including a request rejected by a later admission check. The durable token and lease totals count admitted work. Verify upstream quota and credentials before allowing another paid attempt.

## Worker and leases

Check `docker compose logs worker`, database connectivity, schema version, cleanup time and worker heartbeat. Overdue leases are more than 60 seconds past expiry. The worker records interrupted jobs and retires leases. Leave reservations intact until usage is reconciled. Missing hourly summaries fall back to raw journal reads.

## Public catalogs

Inspect `ai_gateway_feed_age_ratio{feed="AI Model Catalog"}`. A ratio of 1 means the regular index interval elapsed. The example warns after two missed intervals. The series is absent when catalog sync is disabled.

Check worker logs for `Catalog refresh failed`. Confirm the worker can reach `/v1/index.json`, `/v1/changes` and the provider files on the configured HTTPS origin. HTTP 429 pauses requests for the server’s `Retry-After` interval. A digest mismatch can happen during publication. The worker keeps the prior snapshot and retries from the index. Keep private names, connection URLs and credentials out of these checks.

The metric tracks successful index polls, including `304` responses. A compact change check cannot renew the snapshot. For a missing rate, inspect `sources[].stale` and `sources[].checked_at` in the index, then check `pricing_status`, `valid_until`, retirement and any correction expiry on the exact provider listing. Compare [sync settings](../../catalog/README.md#sync-public-model-data) on the worker and router.

## Database connections

Compare in-use and idle connections, checkout time, admission and settlement query durations, and PostgreSQL wait evidence. High checkout time with little query time suggests pool pressure. Check replica counts and PostgreSQL capacity before increasing connection limits. Keep owner and token locks in place.

The router reserves a separate pool of up to four PostgreSQL connections for delivery batches, inventory, queue claims, heartbeat and metrics. Live and queued inference use the primary pool of up to 15 connections. Budget separately for the metadata worker, migrations and any other services. Compare `ai_gateway_database_connections` and `ai_gateway_background_database_connections` by state. Timings for `authorization_query` and `settlement_query` include the query and any lock wait.

## Event loop delay

A monotonic probe wakes every 100 ms while private metrics are enabled. The alert checks p95 scheduling delay over five minutes and fires after five sustained minutes above 10 ms. Check host CPU saturation alongside `ai_gateway_offload_tasks` for CPU, JSON and file slots in use or waiting. Compare these with the `oauth_refresh`, `quota_refresh`, `pool_selection`, `ranking` and `validation` phases. Several phases can overlap. A slow remote service can produce a long phase even with a responsive event loop.

## Inference queue

* `ai_gateway_queue_jobs` and `ai_gateway_queue_oldest_seconds` describe PostgreSQL state across workspaces. When multiple processes share a database, take the maximum across their samples. An overdue job is also counted under running or cancelling.
* `ai_gateway_queue_slots` is process-local. `ai_gateway_queue_wait_seconds` measures submission to claim, including time waiting for a safe capacity retry. A job can be claimed more than once before admission. Use `ai_gateway_queue_events_total` to distinguish claims, reschedules, submissions, duplicate submissions and worker outcomes. Use the execution journal for accounting.
* A stale `ai_gateway_queue_poll_timestamp_seconds` or an overdue heartbeat calls for checking PostgreSQL connectivity, background pool pressure and router logs. If polling is healthy but oldest wait exceeds two minutes, compare slots in use, project capacity and provider limits. Raising worker concurrency cannot override a token or project limit.
* A job without a heartbeat for 45 seconds becomes interrupted during cleanup. The router will not replay it. Reconcile the token-scoped status and trace before deciding on another generation. Use `ai_gateway_background_errors_total` to locate the failing task.
* HTTP metrics distinguish the resource requests (`queue`) from internal dispatch (`job_execution`). Count admitted executions once via `ai_gateway_jobs_total`. A GET poll or status stream never counts as a generation.

## Missing observations

Check `ai_gateway_telemetry_dropped_total` by sink. Console drops indicate a blocked log sink. The bounded logger discards excess records to keep inference responsive. Delivery drops leave final write state unknown. OTLP drops or rejected spans point to collector reachability, endpoint, response format or backpressure. Lower the trace fraction or disable the endpoint during a prolonged outage. Check the journal for charged work before considering a retry.

## Reset decisions

Review subscription windows, eligible accounts, remaining credits and recent attempts. A denied gate or reservation protects an existing limit. An ambiguous reset consumes the daily allowance. Confirm provider state before taking action. Never replay a reset solely because its response was lost.
