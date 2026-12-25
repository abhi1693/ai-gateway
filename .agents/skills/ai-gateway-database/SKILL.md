---
name: ai-gateway-database
description: Plan and verify AI Gateway PostgreSQL schema or data changes through Alembic and safe rollout order.
---

# Change the database safely

Use for schema changes, backfills, indexes, or migration review. Inspect the current Alembic head in
`backend/migrations/`, the models and queries in `backend/storage/`, and the deployment path before editing.
Map existing and new readers and writers, populated data, constraints, and indexes. Identify whether old and new
application revisions must coexist during rollout. Keep migrations in Alembic; do not manually alter an uncertain
database or stamp an older schema as current.

Review PostgreSQL lock and rewrite cost for DDL on populated tables. For a large backfill, use bounded, resumable
work and verify row counts or invariants before switching reads or dropping old columns. Use expand, backfill,
switch, and contract stages when compatibility requires them. A downgrade must preserve data to be called
reversible; otherwise document the forward recovery path and irreversible effects. Check deployment history before
writing upgrade instructions.

Test the migration and affected behavior with the disposable PostgreSQL environment from
`bash scripts/test-postgres.sh`. Validate both a fresh schema and an upgrade path when existing installations are
in scope. The Compose `migrate` service runs before the router and worker; verify its result and the matching image
revision for an authorized rollout. Never infer live migration success from a local test.

The [database-migrations skill](https://github.com/affaan-m/ECC) provides PostgreSQL safety patterns. Adapt its
examples to this repository's Alembic transaction model and measured table sizes; do not impose a generic
reversibility claim or migration topology.
