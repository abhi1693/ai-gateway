---
name: dependency-modernization
description: Review dependency, framework, and provider API upgrades against locked versions and actual application use.
---

# Modernize a dependency without widening the change

Use for Dependabot PRs, security updates, framework upgrades, or provider API migrations. Inspect the installed and
locked versions in `backend/uv.lock`, the npm lockfiles, or Docker and Actions pins. Read upstream release notes and
migration guidance for the exact version span. Search this repository for affected APIs and identify behavior and
generated contracts that must remain compatible before editing.

Make the smallest compatible change and remove superseded code made obsolete by that upgrade. Preserve unrelated
dependency versions. For Python, use uv and keep the lockfile consistent with `backend/pyproject.toml`; the
[official uv skill](https://github.com/astral-sh/agent-plugins/blob/main/plugins/astral/skills/uv/SKILL.md) is a
reference for tool behavior. For FastAPI, prefer installed-version docs and relevant
[official skill](https://github.com/fastapi/fastapi/blob/master/fastapi/.agents/skills/fastapi/SKILL.md) guidance.
For Next.js, read `frontend/node_modules/next/dist/docs/` for the installed version before a generic skill or
codemod. This frontend is a static export; server-side cache recipes do not apply to its API data.

If a provider API changes, verify request and response contracts, streaming/error behavior, model availability,
usage accounting, and pricing units with representative fixtures. Do not hardcode generated pricing datasets. For
OpenAI changes, use the installed `openai-docs` skill to check current API behavior; use the provider's own release
notes for other upstream APIs. For API schema changes, regenerate `frontend/openapi.json` and the Orval client through
the project commands. Verify lockfiles, types, focused integration tests, and the relevant runtime path. Report
adopted changes, deliberately
deferred upgrades, and residual risks. A Dependabot green check does not establish application compatibility.

The [dependency-upgrade skill](https://github.com/wshobson/agents)
is a reference for complex migrations; its generic commands and sample dependency versions are not project policy.
