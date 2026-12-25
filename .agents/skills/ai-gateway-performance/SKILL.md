---
name: ai-gateway-performance
description: Investigate AI Gateway frontend, gateway, or PostgreSQL performance with matched baselines and profiles.
---

# Measure performance before changing it

Use for a performance investigation or optimization, not for routine feature work. Record the route or workload,
revision, data shape, concurrency, environment, and cold or warm state. Reproduce the problem and locate the
bottleneck before adding a cache, index, connection, worker, memo, or dependency. Compare before and after with the
same workload and report both numbers and variance. Keep correctness, access scope, and failure behavior intact.

- Frontend: This Next.js frontend is statically exported and uses TanStack Query. Inspect network request count,
  transferred bytes, JS bundle, render cost, and duplicate refetches. Review cache keys, invalidation, and the shared
  polling defaults in `frontend/src/lib/api/polling.ts`. Do not apply server-side Next.js caching advice to API data.
- Gateway: Separate router overhead and database work from upstream model latency. Use the opt-in local profiles
  `backend/tests/profile_router.py` and `backend/tests/profile_responses.py` through
  `bash scripts/test-postgres.sh --profile` for matching synthetic workloads. Inspect bounded concurrency, timeouts,
  cancellation, and queueing before increasing parallelism.
- PostgreSQL: Inspect query plans, `pg_stat_statements` when enabled, pool wait time, and the existing pool health
  tests. Reproduce changes in an isolated test environment before altering schema, indexes, or pool limits.

Use browser traces when available. The [Vercel React guidance](https://github.com/vercel-labs/agent-skills)
can help choose a frontend hypothesis, and [PostgreSQL guidance](https://github.com/github/awesome-copilot)
can help inspect a query. Neither source establishes a bottleneck without measurements from this app.
For browser timings, use [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) if configured.
For a TanStack Query issue, inspect query keys and polling here before consulting
[tanstack-query-development](https://github.com/axross/skills). For Python CPU, async, or schema work, select the
relevant profiling, async-pattern, or table-design skill in [wshobson/agents](https://github.com/wshobson/agents)
only after the measured bottleneck points there.
