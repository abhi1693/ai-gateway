# Contributing

Thanks for helping improve AI Gateway. For setup and a tour of the project, start with the
[README](README.md#quick-start).

## Propose a change

Search existing issues and pull requests before opening a new one. Choose the matching issue form for bugs,
features, or tasks, and complete its required fields. For a substantial change, open an issue first to discuss
its scope. Make changes on a branch and submit a pull request against `master`; direct pushes to `master` are
restricted. Fill every section of the [pull request template](.github/PULL_REQUEST_TEMPLATE.md) without changing
its headings, order, or verification table. Use `None` for impacts that do not apply.

For CLI or API submissions, pass a body file and validate it before posting:

```sh
python3 .github/scripts/check-issue-template.py --form bug --title "bug: Example" --body-file issue.md
python3 .github/scripts/check-pr-template.py --body-file pr.md
```

Choose `bug`, `feature`, or `task` for the issue form. Read back the submitted issue or PR to confirm its format.

Keep generated pricing snapshots, credentials, `.env` files, and build artifacts out of Git. Report security
issues privately as described in [SECURITY.md](SECURITY.md).

## Local development

```sh
uv sync --project backend --locked --python 3.14
npm --prefix frontend ci
```

After configuring `.env`, run `docker compose up --build --watch` to start the development stack.
For documentation changes, set `DOCS_GATEWAY_URL=http://localhost:4501` in `.env` and run
`docker compose up --build docs`. Open [the local docs](http://localhost:3000/ai-gateway/).

## Checks

Run the checks relevant to your change before opening a pull request. CI runs the full suite, including backend,
frontend, browser, security, image-build, and infrastructure checks.

```sh
bash scripts/check-python.sh
(cd backend && uv run --locked --no-build mypy && uv run --locked --no-build mypy --python-version 3.12)
npm --prefix frontend run typecheck
npm --prefix frontend run test:workspace
npm --prefix backend test
```

For backend behavior changes, run `bash scripts/test-postgres.sh`. For browser behavior changes, run
`bash scripts/test-postgres.sh --browser`. These commands use an isolated local PostgreSQL container.

For docs changes, run the production build and browser checks from the repository root.

```sh
npm --prefix docs ci
DOCS_GATEWAY_URL=http://localhost:4501 npm --prefix docs run ci:test
```

## Regenerate API contracts

After changing browser API models, regenerate the OpenAPI contract and Orval client. Commit both outputs.

```sh
PYTHONPATH=backend uv run --project backend --locked python backend/export_openapi.py
npm --prefix frontend run generate
```

The API Reference uses [the inference OpenAPI document](docs/static/inference.openapi.json).
It covers workspace API token requests to the gateway’s HTTP endpoints under `/v1`.
The browser client uses a separate contract in `frontend/openapi.json`.

After changing inference routes, update the examples and tags in `docs/scripts/export_inference.py`.
Regenerate the document from the registered routes and restart the docs server or rebuild the site.

```sh
(cd backend && PYTHONPATH=. uv run --locked python ../docs/scripts/export_inference.py)
```

Add `--check` to verify the committed schema. Generated pages in `docs/content/operations/` are ignored by Git.

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
