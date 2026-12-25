#!/usr/bin/env bash
# Disposable loopback-only network. Exercise both startup and mid-flight DB loss.
set -euo pipefail
image=${1:?Supply the image under test}
router=""
worker=""
postgres=""
holder=""
cleanup() {
  local status=$?
  for id in "$router" "$worker" "$postgres" "$holder"; do
    if [[ -n $id ]]; then
      if ((status)) && [[ $id == "$router" || $id == "$worker" ]]; then
        docker logs --tail 40 "$id" >&2 || true
      fi
      docker rm -fv "$id" >/dev/null || true
    fi
  done
}
trap cleanup EXIT
holder=$(docker run -d --network none --entrypoint tail postgres:19-alpine -f /dev/null)
network="container:$holder"
postgres=$(docker run -d --network "$network" -e POSTGRES_PASSWORD=fixture postgres:19-alpine)
start_db() {
  for _ in {1..30}; do
    if docker exec "$postgres" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then return; fi
    sleep 1
  done
  echo "Temporary database startup timed out" >&2
  return 1
}
wait_log() {
  local container=$1
  local message=$2
  for _ in {1..30}; do
    if docker logs "$container" 2>&1 | grep -F "$message" >/dev/null; then return; fi
    sleep 1
  done
  echo "Did not see $message" >&2
  return 1
}
expect() {
  local port=$1
  local expected=$2
  local code
  for _ in {1..25}; do
    code=$(docker exec "$router" curl -s -o /dev/null -w '%{http_code}' --max-time 6 \
      -H 'Authorization: Bearer air_fixture' "http://127.0.0.1:$port" || true)
    if [[ $code == "$expected" ]]; then return; fi
    sleep 1
  done
  echo "$port returned $code, expected $expected" >&2
  return 1
}
settings=(--network "$network" --read-only --cap-drop ALL --security-opt no-new-privileges
  -e PGHOST=127.0.0.1 -e PGUSER=postgres -e PGDATABASE=postgres -e DB_PASSWORD=fixture
  -e METADATA_PUBLIC_SYNC=false --tmpfs "/tmp:rw,nosuid,nodev,mode=1777")
start_db
# A second run must be a no-op, including on an upgraded installation.
for _ in 1 2; do docker run --rm "${settings[@]}" "$image" migrate; done
docker stop "$postgres" >/dev/null
worker=$(docker run -d "${settings[@]}" "$image" worker)
router=$(docker run -d "${settings[@]}" \
  -e METRICS_TOKEN="$(openssl rand -hex 32)" -e LOG_FORMAT=json \
  --tmpfs /run/codex:rw,mode=0700,uid=10001,gid=10001 \
  --tmpfs /var/lib/codex:rw,mode=0700,uid=10001,gid=10001 \
  -e CREDENTIAL_ENCRYPTION_KEY="$(openssl rand -base64 32 | tr '/+' '_-')" "$image" router)
wait_log "$worker" 'Waiting for PostgreSQL'
wait_log "$router" 'Waiting for PostgreSQL'
docker start "$postgres" >/dev/null
start_db
wait_log "$worker" 'Metadata worker ready'
expect 4502/readyz 200
expect 4501/v1/models 401
expect 4502/metrics 401
# A denied handshake must never leak URL parameters to the protocol logger.
docker exec "$router" curl --silent --show-error --max-time 5 --output /dev/null \
  -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
  -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' 'http://127.0.0.1:4501/?marker=private-smoke-query'
wait_log "$router" '"event": "websocket"'
if docker logs "$router" 2>&1 | grep -F 'private-smoke-query' >/dev/null; then exit 1; fi
scrape() {
  docker exec "$router" sh -ec 'curl --fail --silent --max-time 3 -H "Authorization: Bearer $METRICS_TOKEN" http://127.0.0.1:4502/metrics'
}
scrape | grep -F 'ai_gateway_ready 1.0' > /dev/null
echo "Both processes recovered from startup outage"
docker stop "$postgres" >/dev/null
expect 4502/livez 200
expect 4502/readyz 503
expect 4501/v1/models 503
scrape | grep -F 'ai_gateway_ready 0.0' > /dev/null
scrape | grep -E '^ai_gateway_database_errors_total [1-9]' > /dev/null
echo "Authenticated metrics stayed available while PostgreSQL was stopped"
docker start "$postgres" >/dev/null
start_db
expect 4502/readyz 200
expect 4501/v1/models 401
echo "Readiness and authentication recovered without restarting the router"
docker stop -t 25 "$router" "$worker" >/dev/null
for id in "$router" "$worker"; do
  [[ $(docker inspect -f '{{.State.ExitCode}}' "$id") == 0 ]]
  if docker logs "$id" 2>&1 | grep -F Traceback >/dev/null; then exit 1; fi
done
echo "Router and metadata worker shut down cleanly"
