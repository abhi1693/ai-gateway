#!/usr/bin/env bash
# Exercise the image before Sonar without changing the release build or gates.
set -euo pipefail
cd "$(dirname "$0")/../.."
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
version=$(python3 -c 'import json; print(json.load(open("backend/package.json"))["version"])')
docker build --iidfile "$scratch/image" --build-arg "APP_VERSION=$version" .
image=$(<"$scratch/image")

# Only the mount is visible to uid 10001. The parent stays private to the runner.
mkdir "$scratch/instrument"
install -d -m 0733 "$scratch/results"
cp -r backend/.venv/lib/python*/site-packages/coverage "$scratch/instrument/"
cp .github/scripts/smoke_coverage.py "$scratch/instrument/sitecustomize.py"
chmod -R a+rX "$scratch/instrument"
SMOKE_COVERAGE_DIR="$scratch" bash scripts/ci/smoke-codex.sh "$image" linux/amd64 "$version"
coverage=(uv run --project backend --locked --no-build coverage)
mkdir -p reports
export COVERAGE_FILE="$PWD/reports/.coverage"
"${coverage[@]}" combine --rcfile=.github/scripts/smoke-coverage.ini "$scratch/results"
"${coverage[@]}" report -m scripts/ci/*.py
cp "$COVERAGE_FILE" reports/coverage-smoke
