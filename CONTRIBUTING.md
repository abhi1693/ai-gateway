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
`bash scripts/test-postgres.sh --browser`. These commands use an isolated local PostgreSQL container. See the
[README test section](README.md#deployment-and-tests) for the full validation sequence.

When changing API response models, regenerate and commit the OpenAPI contract and frontend client as described
in the README. Do not hand-edit generated client files.

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
