#!/usr/bin/env bash
# Run the same PostgreSQL-backed suite as CI without touching the app database.
set -euo pipefail
cd "$(dirname "$0")/.."
target=(backend/tests)
if [[ ${1:-} == --profile ]]; then
  shift
  target=(backend/tests/profile_router.py)
  set -- -s -q "$@"
elif [[ ${1:-} == --profile-responses ]]; then
  shift
  target=(backend/tests/profile_responses.py)
  set -- -s -q "$@"
elif [[ ${1:-} == --browser ]]; then
  shift
  target=(backend/tests/*_browser.py)
fi
export PGHOST=127.0.0.1 PGDATABASE=postgres PGUSER=postgres
DB_PASSWORD=$(openssl rand -hex 24)
export DB_PASSWORD
container=$(POSTGRES_PASSWORD="$DB_PASSWORD" docker run -d -e POSTGRES_PASSWORD -p 127.0.0.1::5432 postgres:19-alpine)
trap 'docker rm -fv "$container" >/dev/null' EXIT
PGPORT=$(docker port "$container" 5432/tcp | cut -d: -f2)
export PGPORT
runner=(uv run --project backend --locked)
if [[ -n ${COVERAGE_FILE:-} ]]; then
  runner+=(--no-build coverage run --source='backend,scripts'
    --omit='*/backend/tests/*,*/backend/migrations/*,*/backend/.venv/*' -m)
fi
for _ in {1..30}; do
  if docker exec "$container" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then
    "${runner[@]}" pytest "${target[@]}" "$@"
    exit 0
  fi
  sleep 1
done
echo "Test PostgreSQL failed to start" >&2
exit 1
