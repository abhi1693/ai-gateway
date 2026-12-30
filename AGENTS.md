# Repository Guidelines

## Start with the current checkout

Check the branch and working tree before editing. Preserve unrelated changes, then locate the owning module, its
tests, and the relevant project documentation. Historical commands and CI results do not prove the current checkout
works. Use the user's requested scope and workflow when it differs from the defaults below.

## Project skills

The repo-local skills in `.agents/skills/` contain application-specific guidance; the linked Superpowers TDD skill
provides the test-first workflow. Read only the skills relevant to the task, and combine them when a change spans
more than one area:

| Area | Task | Skill |
| --- | --- | --- |
| Documentation | Authoring, review, and behavior changes | [Documentation][documentation] |
| Development | Backend, API, provider, or frontend changes | [Implement][implement] |
| Development | OpenAPI and generated browser clients | [Official Orval][orval] |
| Development | Interface design and accessibility | [Design][design] |
| Development | Schema changes and backfills | [Database safety][database] |
| Testing | Features, bug fixes, behavior changes, and refactors | [Superpowers TDD][tdd] |
| Testing | Test selection, browser checks, or CI diagnosis | [Verify][verify] |
| Testing | Lighthouse audits and performance budgets | [Lighthouse][lighthouse] |
| Testing | Diagnose Core Web Vitals, accessibility, SEO, or browser quality | [Web Quality][web-quality] |
| Security | Code, API, or LLM risk review | [Review][review] |
| Performance | Measured frontend, gateway, or database optimization | [Performance][performance] |
| Operations | Observability, reliability, and service alerts | [Operations][operations] |
| Operations | Shared Actions, workflow callers, and release gates | [Workflow quality][workflow] |
| Maintenance | Dependency, framework, or provider API upgrades | [Dependency modernization][dependencies] |

[documentation]: .agents/skills/ai-gateway-documentation/SKILL.md
[implement]: .agents/skills/ai-gateway-implement/SKILL.md
[orval]: https://github.com/orval-labs/orval/blob/master/skills/orval/SKILL.md
[verify]: .agents/skills/ai-gateway-verify/SKILL.md
[review]: .agents/skills/ai-gateway-review/SKILL.md
[design]: .agents/skills/ai-gateway-design/SKILL.md
[workflow]: .agents/skills/github-workflow-quality/SKILL.md
[dependencies]: .agents/skills/dependency-modernization/SKILL.md
[performance]: .agents/skills/ai-gateway-performance/SKILL.md
[database]: .agents/skills/ai-gateway-database/SKILL.md
[operations]: .agents/skills/ai-gateway-operations/SKILL.md
[tdd]: https://github.com/obra/superpowers/blob/main/skills/test-driven-development/SKILL.md
[lighthouse]: https://github.com/nimajafari/lighthouse-skill/blob/main/skills/lighthouse/SKILL.md
[web-quality]: https://github.com/addyosmani/web-quality-skills/blob/main/skills/web-quality-audit/SKILL.md

Read the linked `SKILL.md` for the task. Skills guide the work; they do not authorize deployment, publication, or
unrelated changes. If a skill file is unavailable, use the repository sources named below and report the gap.
Use the installed Superpowers `test-driven-development` skill for behavioral work and apply the mandatory test rules
below even when the skill is unavailable.

For any work that evaluates, proposes, changes, or verifies the interface, follow the Design skill. Scale its
evidence to the change; an investigation or plan does not authorize UI implementation.

## Specialist skill discovery

Use [`find-skills`](https://hub.wardnai.dev/skills/abhi1693/wardn-hub/find-skills) only when a concrete task needs
specialized domain knowledge that the project's existing skills do not adequately cover. Discover one relevant,
audited skill and apply it temporarily. Do not invoke discovery for routine coding, testing, debugging, or
refactoring. Never send repository content, secrets, or private task details to the registry. Persistent installation
requires explicit approval.

## Project Structure & Module Organization

`backend/` contains the FastAPI router, worker entrypoints, domain packages (such as `api/` and `inference/`),
Alembic migrations, and `tests/`. `frontend/src/app/` holds Next.js routes; `frontend/src/ui/` holds reusable UI,
and feature code is grouped by domain. Frontend tests live in `frontend/tests/`. Provider and model definitions live
in `catalog/`; deployment files are in `deploy/` and `compose.yaml`. The hosted documentation lives in `docs/`.
See `docs/static/inference.openapi.json` for the HTTP contract, `deploy/monitoring/` for the operator runbook,
and `examples/` for sample requests.

## Development workflow

For changes spanning backend and frontend, identify the API contract, account or workspace permissions, data
migrations, and generated client impact before editing. Keep implementation in the owning package or feature.
Choose focused tests with `ai-gateway-verify`, then review the diff with `ai-gateway-review` before a PR. Record
actual local and hosted results separately; CI does not establish that a change is deployed or working live.
Define a verifiable outcome, make the smallest change that achieves it, and remove only code made obsolete by that
change. Do not add speculative abstractions, configuration, or tests that mirror implementation details.
Check whether the prior behavior has shipped in production or a release before adding compatibility code, redirects,
or upgrade guidance. For unshipped work, remove superseded files, paths, and documentation within the change scope
instead of keeping legacy placeholders. Document an upgrade path only for a real deployed or released state.
For cross-module, public API, schema, authorization, or deployment changes, trace affected callers, data, generated
contracts, tests, and rollout order before editing. Reconcile that impact map with the final diff.

## Documentation ownership

Read [ai-gateway-documentation][documentation] when writing or reviewing public docs and for every behavioral
change. Check the impact before editing and update affected pages, examples, and README instructions in the same
change. If no public instructions change, explain why in the verification summary.

- Before drafting or editing public documentation, inspect the rendered [GoModel quickstart](https://gomodel.enterpilot.io/docs/getting-started/quickstart),
  sidebar, configuration guides and API reference in a browser. Use its quality as the benchmark. Keep AI Gateway's
  voice, brand, examples and assets original.
- Lead onboarding with a working first request. Separate tutorials, configuration, API reference, and troubleshooting.
- Verify claims against current code, applicable OpenAPI operations, and tests. Run the published cURL, Python, and
  TypeScript examples against the isolated gateway with mock providers, including relevant failures.
- Require CI to check links, search, navigation, and rendered production pages. Keep internal notes in
  `artifacts/engineering/` and out of public pages, assets, and search results. Report any missing checks explicitly.
- Compare the rendered result with the benchmark on desktop and mobile. Fix and recheck editorial, navigation
  and visual gaps before declaring the docs complete. A passing build alone cannot establish quality.

## API contract ownership

- Define browser API request and response bodies, parameters, enums, and error responses in FastAPI and Pydantic.
  Every JSON endpoint consumed by the UI, including account and JSON auth routes, must be in the exported OpenAPI
  contract. Declare actual error status codes and body shapes; TypeScript does not validate runtime JSON.
- Import Orval-generated types, functions, hooks, and query keys wherever applicable. Do not duplicate API DTOs in
  frontend code, hand-edit generated files, or use casts or `any` to hide a contract mismatch.
- Fix incomplete or incorrect generated types at the backend schema or Orval configuration, then regenerate the
  OpenAPI document and client. Keep the shared request mutator for credentials, CSRF, and workspace isolation.
- Handwrite only UI state, derived view models, and transport behavior the generated client cannot express. SSE
  streams and CSV downloads may use the shared transport with Orval-generated URLs and request types. Browser
  navigation and OIDC redirects are outside the JSON client contract.
- CI must regenerate OpenAPI and Orval output, fail on generated differences, typecheck the UI, and run success and
  error path contract tests. Use the official Orval skill for generation and React Query patterns, adapted to this
  repository's existing configuration.

## Browser test layers

- Use pytest with isolated PostgreSQL fixtures for backend behavior. Use Playwright for component interactions and
  browser journeys, and Lighthouse for production-build performance and quality budgets. Keep integrated journeys
  through Next.js, FastAPI, PostgreSQL, authentication, and routing even when a mocked UI test covers the same screen.
- For component tests, keep the React interaction real and supply API responses from Orval-generated typed fixtures or
  handlers when supported by the installed version. For UI E2E, run the actual Next.js app and navigation; mock only
  backend HTTP boundaries with Playwright routes or MSW. For integrated E2E, keep the backend and database real and
  replace only external model providers and other third-party services with deterministic local fixtures.
- Never duplicate API DTOs in mocks, call paid AI providers from automated tests, or mock away the behavior under
  test. Cover success, empty, loading, validation errors, 401, 403, 429, 500, streaming interruptions, and timeouts
  where relevant. Assert user-visible outcomes with accessible roles and text rather than private implementation
  details. Use Playwright's [best practices](https://playwright.dev/docs/best-practices) and the Orval skill.
- Run independent Playwright tests in parallel. Give each worker its own browser context, account or workspace,
  database schema when integrated, and artifact path. Prove fixture isolation before raising worker counts or
  sharding; browser isolation alone does not isolate database state. The workspace journey supports
  `npm --prefix frontend run test:workspace`. CI runs three Playwright shards on separate runners with one worker
  per runner. Use `--shard=I/3` to reproduce a single CI shard locally.
- CI also runs three PostgreSQL backend shards and three integrated browser shards on separate runners. Pass
  `--test-shard=I/3` to pytest to reproduce their collection; the backend CI script accepts `I 3` as arguments.

## Build, Test, and Development Commands

- `docker compose up --build --watch` runs the integrated stack locally. Restart Watch after changing Compose
  settings or `.env`.
- `npm --prefix frontend run dev` starts the Next.js development server; `npm --prefix frontend run build` checks
  its production build.
- `bash scripts/check-python.sh` runs isort, Black, Flake8, and Ruff. Use `--fix` to apply formatting and safe fixes.
- `(cd backend && uv run --locked --no-build mypy && uv run --locked --no-build mypy --python-version 3.12)` checks
  strict Python types for both CI targets.
- `npm --prefix frontend run typecheck` checks TypeScript; `npm --prefix backend test` runs the Node tests.
- `npm --prefix frontend run lighthouse -- --categories=performance,agentic-browsing https://example.org/`
  audits any supplied HTTP(S) URL three times on mobile and desktop. Use `--categories=all` or omit the option for
  every available Lighthouse category. Reports are saved under `frontend/diagnostics/lighthouse/`.

## Coding Style & Naming Conventions

Use Python 3.12 compatible syntax, four-space indentation, type annotations, `snake_case` modules/functions, and
`PascalCase` classes. Black and isort use an 88-character line length. Use TypeScript for frontend code, `PascalCase`
React components, and existing kebab-case filenames. Keep backend domain code in its package rather than adding root
modules. Reuse shared UI controls before adding feature-specific variants. When API response models change,
regenerate `frontend/openapi.json` and the Orval client using the README commands; do not edit generated client code
by hand.

## Testing Guidelines

Backend tests use pytest and pytest-asyncio under `backend/tests/`; name test modules `test_*.py`. Run
`bash scripts/test-postgres.sh` for backend behavior and add `--browser` for browser changes. The script creates a
disposable PostgreSQL 19 container. Frontend tests live in `frontend/tests/`; run `npm --prefix frontend run ci:test`
and `npm --prefix frontend run test:workspace`. Add focused tests for changed behavior. The SonarCloud quality gate
requires at least 80% coverage on new code when its analysis runs.
Before and after frontend changes, audit representative pages on mobile and desktop with a served production build.
Include authenticated pages where applicable; for AI Gateway, cover the overview and playground with controlled test
data rather than only the login page. Run Lighthouse at least three times per page and device under matching
conditions and retain reports. After the related changes are committed, document regressions and actual results in
the GitHub issue with the commit reference. Use the Lighthouse skill to measure and the Web Quality skill to diagnose
findings. Fix underlying issues rather than suppressing audits or weakening thresholds. Never sacrifice
functionality, accessibility, or tracking to improve a score. Lighthouse must include Performance, Accessibility,
Best Practices, SEO, and Agentic Browsing results where supported. Its reports complement browser and backend tests
and do not prove accessibility conformance or real-user performance.

## Test Coverage Requirements

- Every behavioral change, feature, bug fix, or refactor must have a corresponding meaningful automated test.
- For bug fixes and new behavior, write the test first and confirm it fails for the expected reason before
  implementing the change. Follow the red-green-refactor cycle in the Superpowers TDD skill.
- Test success paths, relevant edge cases, and failure paths. Use existing integration fixtures and test
  infrastructure.
- Never weaken assertions, skip failing tests, or mock away the behavior being tested merely to pass CI.
- For documentation-only, configuration, or generated-file changes, run the appropriate validation rather than
  inventing meaningless tests.
- Keep test commands and actual results locally while changes are uncommitted. After committing, record them in the
  associated GitHub issue with the commit reference before closing it.
- Require at least 80% coverage for every code change shipped; aim for 100% meaningful coverage. Keep the existing
  SonarCloud 80% new-code coverage gate. Coverage alone does not prove that behavior is correctly tested.

## Test Integrity

- Tests must assert intended behavior derived from requirements, documented contracts, and established invariants,
  not simply mirror the implementation.
- If a valid test fails, fix the implementation. Never change the expected result merely to accommodate incorrect
  logic.
- Test both happy and unhappy paths, including invalid inputs, boundary conditions, authorization failures, and
  dependency failures where relevant.
- Change an existing test's expectations only when the intended behavior has legitimately changed or the test is
  demonstrably incorrect. Record the reason locally, then document it in the GitHub issue after committing the change.
- Never add superficial assertions or redundant tests solely to increase coverage.

The objective is correctness, not a green CI badge.

## SonarQube review

- Before pushing code, use the connected SonarQube tools to inspect the current PR analysis, or the target branch if
  the PR has no analysis yet. Read the quality gate conditions, new issues, and changed-file coverage. Check which
  commit was analyzed; an earlier result does not validate uncommitted changes.
- Run local SonarQube analysis on changed files through the available CLI or IDE integration when possible. Run the
  relevant tests and inspect their coverage reports. If local analysis is unavailable, state that limit before the
  push and do not claim that SonarQube has approved the change.
- After pushing, inspect the SonarQube CI job for the pushed commit, including report-import warnings, new issues,
  coverage, and the final quality gate. Fix failures and repeat until the current commit passes. Do not weaken the
  quality gate or hide findings to make CI green. Exclude test configuration from coverage only when it is not
  shipped application behavior, and document the reason.

## GitHub Issue Tracking

- For substantial work, create a GitHub issue before implementation or reuse an existing issue covering the same
  scope. Follow the repository's issue templates. Routine, trivial edits do not require a separate issue.
- Set the issue type, relevant existing labels, and applicable standard fields. Do not invent labels or field values.
  Break broad work into focused sub-issues under a parent issue when the parts have distinct outcomes or verification.
- Issue descriptions may state planned scope and acceptance criteria before implementation. Do not add issue comments
  about findings, design decisions, root causes, trade-offs, blockers, test results, or risks from uncommitted changes.
  Those conclusions can change during implementation and review. Keep them in local notes until the related change is
  committed. Then use issue comments as the durable engineering record and identify the commit or PR revision.
- Write issue descriptions and comments in the repository owner's voice. Use natural, concise engineering language.
  Avoid AI commentary, self-references, generic status updates, and claims without evidence.
- Never include credentials, private data, or unredacted sensitive logs.
- Link the implementation PR to the issue. Record final verification results before closing the issue.

## Commits, Pull Requests & Security

Recent commits use short imperative subjects, such as “Simplify chat stream handling and test provider error
boundaries.” Work on a branch and open a PR against `master`. Follow `.github/PULL_REQUEST_TEMPLATE.md` exactly:
explain why and what changed, record verification results, and complete the impact and review sections. Link a relevant
issue and include a screenshot or request/response example when useful. Keep credentials, `.env`, generated pricing
snapshots, and build artifacts out of Git; report vulnerabilities through `SECURITY.md`.

When working on an open PR, read its conversation comments, reviews, inline threads, and automated findings before
editing and again before declaring the PR ready. Address each actionable comment with a fix or an evidence-based
explanation. After committing the related change, reply with the commit and verification result; resolve an inline
thread only when its concern is addressed. Recheck new comments and the current-head checks after each push. Do not
silently dismiss findings or claim that an older analysis validates the latest commit.

## Issue and PR Submission Format

Choose the matching form in `.github/ISSUE_TEMPLATE/` before opening an issue. Complete every required field. For
CLI or API submissions, preserve the form's field labels and order, then run
`python3 .github/scripts/check-issue-template.py --form bug --title "bug: Example" --body-file issue.md`.
Use `feature` or `task` with the matching title prefix for those forms.
Do not use a blank issue or change a template to make a submission fit.

Fill `.github/PULL_REQUEST_TEMPLATE.md` in place before opening or editing a PR. Preserve its headings, order,
verification table, impact bullets, and checklist. Use `None` for inapplicable impacts and explain skipped checks.
For CLI or API submissions, run `python3 .github/scripts/check-pr-template.py --body-file pr.md` before posting.
Submit the body from a file and read back the issue or PR to confirm the format. Do not replace the template with
a custom summary or edit the template file merely to make a submission fit.
