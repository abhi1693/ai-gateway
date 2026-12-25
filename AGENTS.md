# Repository Guidelines

## Project Structure & Module Organization

`backend/` contains the FastAPI router, worker entrypoints, domain packages (such as `api/` and `inference/`),
Alembic migrations, and `tests/`. `frontend/src/app/` holds Next.js routes; reusable UI lives in
`frontend/src/ui/`, while domain modules live in `frontend/src/features/`; tests live in `frontend/tests/`. Provider
and model definitions live in `catalog/`; deployment files are in `deploy/` and `compose.yaml`. See `docs/` and
`examples/` for API notes and sample requests.

## Build, Test, and Development Commands

- `docker compose up --build --watch` runs the integrated stack locally. Restart Watch after changing Compose
  settings or `.env`.
- `npm --prefix frontend run dev` starts the Next.js development server; `npm --prefix frontend run build` checks
  its production build.
- `bash scripts/check-python.sh` runs isort, Black, Flake8, and Ruff. Use `--fix` to apply formatting and safe fixes.
- `(cd backend && uv run --locked --no-build mypy && uv run --locked --no-build mypy --python-version 3.12)` checks
  strict Python types for both CI targets.
- `npm --prefix frontend run typecheck` checks TypeScript; `npm --prefix backend test` runs the Node tests.

## Coding Style & Naming Conventions

Use Python 3.12 compatible syntax, four-space indentation, type annotations, `snake_case` modules/functions, and
`PascalCase` classes. Black and isort use an 88-character line length. Use TypeScript for frontend code, `PascalCase`
React components, and existing kebab-case filenames. Keep backend domain code in its package rather than adding root
modules. When API response models change, regenerate `frontend/openapi.json` and the Orval client using the README
commands; do not edit generated client code by hand.

## Testing Guidelines

Backend tests use pytest and pytest-asyncio under `backend/tests/`; name test modules `test_*.py`. Run
`bash scripts/test-postgres.sh` for backend behavior and add `--browser` for browser changes. The script creates a
disposable PostgreSQL 18 container. Frontend tests live in `frontend/tests/`; run `npm --prefix frontend run ci:test`
and `npm --prefix frontend run test:workspace`. Add focused tests for changed behavior. The SonarCloud quality gate
requires at least 80% coverage on new code when its analysis runs.

## Commits, Pull Requests & Security

Recent commits use short imperative subjects, such as “Simplify chat stream handling and test provider error
boundaries.” Work on a branch and open a PR against `master`. Follow `.github/PULL_REQUEST_TEMPLATE.md` exactly:
explain why and what changed, record verification results, and complete the impact and review sections. Link a relevant
issue and include a screenshot or request/response example when useful. Keep credentials, `.env`, generated pricing
snapshots, and build artifacts out of Git; report vulnerabilities through `SECURITY.md`.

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
