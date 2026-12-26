#!/usr/bin/env bash
set -euo pipefail
image=$1
architecture=${2#linux/}
version=$3
coverage=()
if [[ -n ${SMOKE_COVERAGE_DIR:-} ]]; then
  coverage=(
    --mount "type=bind,src=$SMOKE_COVERAGE_DIR/instrument,dst=/instrument,readonly"
    --mount "type=bind,src=$SMOKE_COVERAGE_DIR/results,dst=/reports"
    -e PYTHONPATH=/instrument -e COVERAGE_CORE=pytrace
  )
fi
container=""
postgres=""
cleanup() {
  if [[ -n "$container" ]]; then docker rm -f "$container" >/dev/null || true; fi
  if [[ -n "$postgres" ]]; then docker rm -fv "$postgres" >/dev/null || true; fi
}
trap cleanup EXIT
trap 'echo "Smoke test failed at line $LINENO" >&2; if [[ -n "$container" ]]; then docker logs "$container" >&2; fi' ERR
[[ $(docker image inspect "$image" --format '{{.Architecture}}') = "$architecture" ]]
# Verify the default runtime and CLI pin.
[[ $(docker image inspect "$image" --format '{{json .Config.Entrypoint}}') = '["sh","/opt/codex/entrypoint.sh"]' ]]
[[ $(docker image inspect "$image" --format '{{.Config.User}}') = '10001:10001' ]]
expected_version=$(python3 -c 'import json; print(json.load(open("backend/package.json"))["dependencies"]["@openai/codex"])')
actual_version=$(docker run --rm --network none "$image" --version)
[[ "$actual_version" = "codex-cli $expected_version" ]]
container=$(docker run -d --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user 10001:10001 --memory 1g \
  --tmpfs /tmp:rw,nosuid,nodev,size=128m,mode=1777 \
  --tmpfs /var/lib/codex:rw,nosuid,nodev,size=128m,mode=0700,uid=10001,gid=10001 \
  --tmpfs /var/lib/codex-runtime:rw,nosuid,nodev,size=64m,mode=0700,uid=10001,gid=10001 \
  --tmpfs /run/codex:rw,nosuid,nodev,size=1m,mode=0700,uid=10001,gid=10001 \
  "${coverage[@]}" -e CODEX_SQLITE_HOME=/var/lib/codex-runtime \
  --mount "type=bind,src=$PWD/scripts/ci,dst=/opt/router-smoke,readonly" \
  --entrypoint node "$image" /opt/router-smoke/smoke-codex.cjs "$version")
# Test the pinned CLI against an offline model fixture.
# Wait is bounded even if a child fails to exit or its protocol stops responding.
status=$(timeout 75 docker wait "$container")
docker logs "$container"
[[ "$status" = 0 ]]
docker rm "$container" >/dev/null
container=""
echo "Codex $actual_version on $architecture passed native lifecycle checks"

# Share an isolated loopback interface with PostgreSQL. Neither container has egress.
DB_PASSWORD=$(openssl rand -hex 24)
export DB_PASSWORD
postgres=$(POSTGRES_PASSWORD="$DB_PASSWORD" docker run -d --network none -e POSTGRES_PASSWORD postgres:19-alpine)
for _ in {1..30}; do
  if docker exec "$postgres" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
  sleep 1
done
for suite in http router; do
  docker exec "$postgres" createdb -U postgres "$suite"
  docker run --rm --network "container:$postgres" --read-only --cap-drop ALL \
    "${coverage[@]}" -e PGHOST=127.0.0.1 -e PGUSER=postgres -e PGDATABASE="$suite" -e DB_PASSWORD \
    --tmpfs /run/codex:rw,nosuid,nodev,mode=0700,uid=10001,gid=10001 \
    --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
    --tmpfs /var/lib/codex:rw,mode=0700,uid=10001,gid=10001 \
    --mount "type=bind,src=$PWD/scripts/ci,dst=/smoke,readonly" \
    --entrypoint /opt/codex/.venv/bin/python "$image" "/smoke/$suite-smoke.py"
done

bash scripts/ci/smoke-recovery.sh "$image"
