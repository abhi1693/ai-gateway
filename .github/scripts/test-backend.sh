#!/usr/bin/env bash
set -euo pipefail

# python-ci assigns a random host port to its PostgreSQL service.
PGPORT=$(python3 -c 'import os, urllib.parse; print(urllib.parse.urlsplit(os.environ["CI_DATABASE_URL"]).port)')
export PGPORT PGHOST=127.0.0.1 PGUSER=ci PGDATABASE=ci DB_PASSWORD=ci
mkdir -p reports
coverage=(uv run --project backend --locked --no-build coverage)
status=0
"${coverage[@]}" run --source=backend --omit='*/backend/tests/*,*/backend/migrations/*,*/backend/.venv/*' -m pytest backend/tests --junitxml=reports/backend.xml || status=$?
"${coverage[@]}" xml -o reports/coverage.xml
"${coverage[@]}" report --skip-covered | tee reports/coverage.txt
exit "$status"
