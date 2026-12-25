---
name: ai-gateway-implement
description: Implement AI Gateway backend, API, provider, data, and frontend features while preserving contracts.
---

# Implement an AI Gateway change

Use this skill for application behavior changes. Inspect the current tree and affected tests, and identify the
existing owner of the behavior before editing. Keep a change in its domain package or feature folder;
do not add a new top-level module merely to make an import shorter.
Define the behavior that will demonstrate success. Prefer the smallest compatible edit; avoid speculative adapters,
single-use abstractions, and cleanup unrelated to the request. When a change leaves an import or path unused, remove
that orphan. The [Karpathy Guidelines](https://github.com/multica-ai/andrej-karpathy-skills)
are an optional deeper review of scope and complexity.
For a cross-module or high-risk change, follow the `change-impact` approach: trace actual imports, API consumers,
schema use, generated files, tests, and deployment effects before editing. Recheck the completed diff for scope
drift. The [source skill](https://github.com/affaan-m/ECC) is a review aid, not a requirement for a new plan file.

## Preserve the application's boundaries

- Keep account and workspace authorization tied to the signed-in session and current workspace. Check the protected
  page and API paths involved in the change; a frontend scope alone is not an authorization boundary.
- Treat provider credentials, OAuth grants, token secrets, prompts, and response bodies as sensitive. Preserve CSRF
  checks and avoid putting secrets in URLs, logs, fixtures, or generated artifacts.
- For inference, streaming, and background jobs, preserve request cancellation, error reporting, and usage accounting.
  Test the failure path and the successful response shape when those behaviors change.
- For nested aliases, costs, and budgets, preserve policy tightening, workspace isolation, and explicit handling of
  unknown usage or pricing. Public pricing data does not grant model access. Keep budgets directly discoverable and
  leave alert modes out until notification delivery exists. Keep generated pricing datasets out of Git; supplied
  provider rates are refreshed through runtime snapshots.
- Put schema changes in Alembic migrations and test them with the data paths they affect. Check whether a downgrade
  can preserve the new data before claiming reversibility. Read `ai-gateway-database` for schema or backfill work.

## Keep API and UI contracts aligned

When FastAPI response models or routes change, regenerate `frontend/openapi.json` with `backend/export_openapi.py`
and the Orval client with `npm --prefix frontend run generate` using the commands in `README.md`. Review the generated
diff; do not hand-edit the client. Follow the API contract ownership rule in `AGENTS.md` and consult the
[official Orval skill](https://github.com/orval-labs/orval/blob/master/skills/orval/SKILL.md) for generated React
Query hooks and client configuration. Use the shared controls and patterns in `frontend/src/ui/README.md` for interface
changes. Keep provider and permission decisions in the feature layer rather than shared controls.
For FastAPI or Next.js framework changes, check the installed versions and their matching documentation first. Use
the [official FastAPI skill](https://github.com/fastapi/fastapi/blob/master/fastapi/.agents/skills/fastapi/SKILL.md)
only for the affected API pattern; it does not prescribe this app's layout or dependency set. For Next.js, prefer
`frontend/node_modules/next/dist/docs/` over a generic upgrade recipe.

Choose focused verification with `ai-gateway-verify`. If the change affects a user-facing task, also read
`ai-gateway-design`. Report what was checked and what remains unverified.
