# AI Gateway performance

How long does the gateway take when the model answers immediately? On December 30, 2026,
a single client calling `POST /v1/responses` through a direct route saw **13.78 ms median
latency** for a JSON response. Routing through a two-target alias took **16.70 ms**.
Both paths include authentication and a local PostgreSQL database.

This is an in-process benchmark. It excludes HTTP sockets on both sides of the gateway,
TLS, a production web server and model generation. Use it to track changes to the router
under the same conditions. It cannot predict production capacity or rank gateways tested
with different load generators, hardware or timing boundaries.

## Results

All 4,800 measured requests passed the profile's checks. Each row summarizes three runs
of 200 requests. Times are in milliseconds. **First text** measures the median time until
the application emits the first text delta. **RPS** counts completed requests per second.

| Route | Format | Concurrent | p50 | p95 | p99 | First text | RPS | RPS range |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct | JSON | 1 | 13.78 | 18.86 | 21.08 | — | 71.26 | 67.09–73.73 |
| Direct | SSE | 1 | 12.99 | 18.32 | 23.09 | 8.62 | 74.19 | 66.87–74.95 |
| Alias | JSON | 1 | 16.70 | 23.57 | 24.92 | — | 58.65 | 54.64–74.30 |
| Alias | SSE | 1 | 17.33 | 24.27 | 26.88 | 12.54 | 55.67 | 53.58–74.28 |
| Direct | JSON | 4 | 23.78 | 34.53 | 137.45 | — | 127.96 | 120.24–131.48 |
| Direct | SSE | 4 | 25.08 | 33.27 | 38.31 | 18.70 | 136.02 | 132.27–153.17 |
| Alias | JSON | 4 | 31.00 | 40.51 | 46.42 | — | 112.24 | 100.50–115.49 |
| Alias | SSE | 4 | 35.38 | 44.49 | 49.42 | 28.71 | 100.24 | 96.43–114.70 |

**The largest tail spike occurred on direct JSON requests at concurrency four.**
The p99 was 127.43, 137.45 and 147.43 ms across the three runs. Every request over 100 ms
in this case occurred within the first 24 measured requests. This was the first concurrent
case in each run, and warm-up was sequential. The data cannot isolate the cause or show
that streaming avoids these spikes. All samples are included.

[Raw run 1](2026-12-30/run-1.jsonl) · [Raw run 2](2026-12-30/run-2.jsonl) · [Raw run 3](2026-12-30/run-3.jsonl)

## What ran

- **Gateway** — [818461c](https://github.com/abhi1693/ai-gateway/tree/818461c647a97e707f7cbfa696b477935a3b89f4)
  with [profile reporting changes](../backend/tests/profile_responses.py) in `6404afe`.
  One Python 3.14.9 process, one event loop and a shared API token. The test mounts the
  inference router in FastAPI and uses HTTPX's ASGI transport. Database phase instrumentation is enabled.
- **Host** — Ubuntu 26.04.1 LTS on VMware, Linux 7.0.0-56-generic, 16 virtual CPUs
  (AMD Ryzen Threadripper 3970X), 30 GiB RAM visible to the VM. The host was shared.
- **Database** — PostgreSQL 19.0 in Docker 28.3.2 on the same VM, with a fresh container
  per run, pooled connections and connection health checks enabled.
  The `postgres:19-alpine` image digest was
  `sha256:6b82e2d3451fb17269ec8993e3aaad8e02f8d729c8c207a0a3cb83a3e938b6b8`.
- **Request** — Input `hi`, maximum 32 output tokens, `store: false`. The mock replies
  `Hi` as JSON or a server-sent event (SSE) stream with a single text delta.
  The profile checks that 200 requests produce 200 inference
  POSTs per case. It verifies HTTP 200 and either JSON text or a streaming delta and completion.
- **Routes** — Direct selects `a/m`. Alias selects `test`, configured with `a/m` then
  `b/m`. The primary succeeds. These results do not measure recovery from an outage.

## How to reproduce

Use Docker, Bash, OpenSSL and uv. From a checkout of this report, run the following
from the repository root. The script creates and removes its own database.
No provider key or running gateway is required.

```bash
set -euo pipefail
mkdir -p artifacts/benchmarks
export PROFILE_REQUESTS=200 PROFILE_SAMPLES=1 PROFILE_TOKENS=shared PROFILE_PRE_PING=1
for run in 1 2 3; do
  bash scripts/test-postgres.sh --profile-responses > "artifacts/benchmarks/run-$run.log"
  grep '^{"model"' "artifacts/benchmarks/run-$run.log" > "artifacts/benchmarks/run-$run.jsonl"
  test "$(wc -l < "artifacts/benchmarks/run-$run.jsonl")" -eq 8
done
```

The [profile](../backend/tests/profile_responses.py) runs cases in table order against
the same database within each run. It sends five sequential warm-up requests before each
case and excludes them from the measurements. It waits for each group of one or four
requests to finish before starting the next group. There is no fixed arrival rate.
A failed response assertion stops the run. This design cannot measure sustained overload
or estimate an error rate under saturation.

## Check the numbers

Each JSON line records one case. Each pair in `samples_ms` gives the time from just
before the client POST until the full response returns, followed by the time to the
first text delta (zero for JSON). Divide `requests` by `elapsed_s` for throughput.
The phase timings overlap and should not be added together.

For each run, sort samples and select the nearest-rank percentile. With 200 requests,
p99 is the third slowest observation. The table takes the median of the three per-run
values for each metric, with minimum and maximum throughput alongside. The short runs
make p99 especially sensitive to individual delays.

Recompute and verify the published table and sample counts with the
[results test](../backend/tests/test_benchmark_results.py).

```bash
uv run --project backend --locked pytest -q backend/tests/test_benchmark_results.py
```
