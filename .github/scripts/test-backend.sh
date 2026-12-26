#!/usr/bin/env bash
set -euo pipefail

# python-ci assigns a random host port to its PostgreSQL service.
PGPORT=$(python3 -c 'import os, urllib.parse; print(urllib.parse.urlsplit(os.environ["CI_DATABASE_URL"]).port)')
export PGPORT PGHOST=127.0.0.1 PGUSER=ci PGDATABASE=ci DB_PASSWORD=ci
mkdir -p reports
coverage=(uv run --project backend --locked --no-build coverage)
shard=${1:-}
count=${2:-}
pytest_args=(backend/tests)
report=reports/backend.xml
if [[ -n $shard ]]; then
  [[ $shard =~ ^[1-9][0-9]*$ && $count =~ ^[1-9][0-9]*$ ]] || exit 2
  pytest_args+=("--test-shard=$shard/$count")
  report="reports/backend-shard-$shard.xml"
  export COVERAGE_FILE="$PWD/reports/.coverage-shard-$shard"
fi
status=0
"${coverage[@]}" run --source=backend,scripts --omit='*/backend/tests/*,*/backend/migrations/*,*/backend/.venv/*' \
  -m pytest "${pytest_args[@]}" "--junitxml=$report" --junitprefix=backend || status=$?
if [[ -n $shard ]]; then
  cp "$COVERAGE_FILE" "reports/coverage-shard-$shard"
else
  "${coverage[@]}" xml -o reports/coverage.xml
  "${coverage[@]}" report --skip-covered | tee reports/coverage.txt
fi
exit "$status"
