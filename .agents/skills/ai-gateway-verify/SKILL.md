---
name: ai-gateway-verify
description: Select and run meaningful AI Gateway checks for changed behavior or diagnose a specific CI failure.
---

# Verify an AI Gateway change

Use this skill when selecting tests, validating a change, or investigating CI. Start with a focused check that can
fail for the changed behavior. Broaden only for a cross-cutting risk or a required gate. Do not add tests that only
mirror implementation or claim that a passing command proves an untested deployment.
For features, bug fixes, behavior changes, and refactors, follow the mandatory test coverage and integrity rules in
`AGENTS.md` and use the installed Superpowers `test-driven-development` skill. Confirm that a test for new behavior or
a bug fix fails for the expected reason before implementation. For complex bugs, use the installed Superpowers
systematic-debugging and verification-before-completion skills when they help establish a reproducer and observed
result. Validate documentation-only, configuration, and generated-file changes with relevant checks.

| Change | Relevant local checks |
| --- | --- |
| Python behavior | `bash scripts/check-python.sh`; `bash scripts/test-postgres.sh -k 'focused_case'` |
| Python types | Run both strict mypy targets below. |
| Frontend logic | `npm --prefix frontend run ci:test`; `npm --prefix frontend run typecheck` |
| Rendered UI | `npm --prefix frontend run build`; `npm --prefix frontend run test:workspace` |
| Frontend change | Before/after Lighthouse audits: three runs per representative page and device. |
| Backend browser flow | `bash scripts/test-postgres.sh --browser` |
| Codex worker | `npm --prefix backend test` |
| Deployment files | `bash .github/scripts/check-infrastructure.sh` |

```sh
(
  cd backend &&
    uv run --locked --no-build mypy &&
    uv run --locked --no-build mypy --python-version 3.12
)
```

`scripts/test-postgres.sh` starts a disposable PostgreSQL 19 container. Its `-k` argument selects pytest cases from
`backend/tests`; the `--browser` mode runs browser integration files. Run the browser checks when the changed path
needs them and the local browser is available. Build the frontend export before either browser suite; the workspace
test reads that export.

For API model changes, run the export and Orval generation commands in `README.md`, then inspect the contract diff.
Run `backend/tests/test_browser_api_contract.py` for browser API schema changes and relevant PostgreSQL success and
error path tests for the changed endpoint. Confirm the generated operation, request and response shapes, and error
statuses match runtime JSON. The shared Node CI workflow checks generated files against HEAD after `ci:generate`;
typechecking cannot establish runtime response correctness.
For interface changes, select the affected journeys and states with `ai-gateway-design` and
record browser and manual screen evidence separately. The static export tests use synthetic data.

Use the existing Playwright browser suites for repeatable flows. Use
[playwright-cli](https://github.com/microsoft/playwright-cli) for exploratory checks against a verified local target
when available; record route, viewport, data state, action, and result. A build or screenshot alone does not prove
the interaction. Never use real credentials in saved browser state or review artifacts.
The workspace journey uses Playwright Test and independent contexts per viewport. Run it with `--workers=N` or
`--shard=I/3` through `npm --prefix frontend run test:workspace -- ...`; local runs use three workers, while CI runs
three shards on separate runners with one worker each. Keep browser artifacts separate per test and retain traces on
failures. The PostgreSQL-backed pytest browser suite is the integrated E2E gate; do not replace it with intercepted
HTTP responses. Follow the layers in
`AGENTS.md` and use Orval-generated fixture contracts for new mocked API responses where supported.

For public API schema changes, consider a pinned [oasdiff](https://github.com/oasdiff/oasdiff) comparison of the base
and regenerated OpenAPI files. Review its findings alongside `backend/tests/test_client_contract.py` and
streaming/retry tests; a schema diff does not describe those behaviors. Do not add a CI dependency until the
comparison is validated on this contract.

For a hosted failure, inspect the exact run, head SHA, failing job, and its logs before changing code or policy.
Use `github-workflow-quality` when the fix touches a workflow or shared Actions contract. The
[gh-fix-ci skill](https://github.com/JetBrains/skills/blob/main/gh-fix-ci/SKILL.md) offers log inspection helpers;
its approval step does not replace authorization already given for the fix.
Before a push, query SonarQube for the PR's latest analyzed revision, quality gate conditions, new issues, and
changed-file coverage. Use local SonarQube analysis for changed files when available; never present the prior
revision's result as a check of uncommitted work. Follow the mandatory SonarQube review in `AGENTS.md`.
The CI workflow in `.github/workflows/ci.yml` includes backend, typing, frontend, browser, infrastructure, security,
SonarQube, container verification, and `Required`; some jobs run conditionally. Distinguish passed, skipped,
pending, and unobserved results. Inspect the PR's actual SonarQube gate conditions and new issues after analysis;
check report-import warnings when coverage or test reports changed. SonarQube's new-code coverage gate is a hosted
result, not a substitute for behavior tests. Stop polling when the user asks and report the last observed status.
