#!/usr/bin/env bash
set -euo pipefail
image=$1
architecture=${2#linux/}
version=$3
container=""
tls_initializer=""
tls_volume=""
fixture_directory=$(mktemp -d "${TMPDIR:-/tmp}/router-codex-smoke.XXXXXX")
cleanup() {
  if [[ -n "$container" ]]; then docker rm -f "$container" >/dev/null || true; fi
  if [[ -n "$tls_initializer" ]]; then docker rm -f "$tls_initializer" >/dev/null || true; fi
  if [[ -n "$tls_volume" ]]; then docker volume rm "$tls_volume" >/dev/null || true; fi
  rm -rf "$fixture_directory"
}
trap cleanup EXIT
trap 'echo "Codex native smoke failed at line $LINENO" >&2; if [[ -n "$container" ]]; then docker logs "$container" >&2; fi; if [[ -n "$tls_initializer" ]]; then docker logs "$tls_initializer" >&2; fi' ERR
[[ $(docker image inspect "$image" --format '{{.Architecture}}') = "$architecture" ]]
# Verify the default runtime and CLI pin.
[[ $(docker image inspect "$image" --format '{{json .Config.Entrypoint}}') = '["sh","/opt/codex/entrypoint.sh"]' ]]
[[ $(docker image inspect "$image" --format '{{.Config.User}}') = '10001:10001' ]]
expected_version=$(python3 -c 'import json; print(json.load(open("backend/package.json"))["dependencies"]["@openai/codex"])')
actual_version=$(docker run --rm --network none "$image" --version)
[[ "$actual_version" = "codex-cli $expected_version" ]]
# Synthetic, short-lived TLS material only. No operator credentials or home mount.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
  -addext subjectAltName=DNS:localhost -keyout "$fixture_directory/key.pem" \
  -out "$fixture_directory/cert.pem" >/dev/null 2>&1
chmod 755 "$fixture_directory"
chmod 644 "$fixture_directory/key.pem" "$fixture_directory/cert.pem"
# Match the Fleet Secret volume's root ownership, fsGroup and 0440 file mode.
# Only this Docker volume is chowned; the bind-mounted host fixtures stay untouched.
cat > "$fixture_directory/tls-init.cjs" <<'JS'
const fs = require("node:fs");
for (const name of ["cert.pem", "key.pem"]) {
  const destination = `/run/smoke-tls/${name}`;
  fs.writeFileSync(destination, fs.readFileSync(`/run/tls-source/${name}`), { mode: 0o440 });
  fs.chownSync(destination, 0, 10001);
  fs.chmodSync(destination, 0o440);
}
fs.chownSync("/run/smoke-tls", 0, 10001);
fs.chmodSync("/run/smoke-tls", 0o550);
JS
chmod 644 "$fixture_directory/tls-init.cjs"
tls_volume=$(docker volume create --label router.ci.fixture=codex-tls)
tls_initializer=$(docker create --network none --read-only --cap-drop ALL --cap-add CHOWN \
  --security-opt no-new-privileges --user 0:0 \
  --mount "type=bind,src=$fixture_directory,dst=/run/tls-source,readonly" \
  --mount "type=volume,src=$tls_volume,dst=/run/smoke-tls" \
  --entrypoint node "$image" /run/tls-source/tls-init.cjs)
timeout 20 docker start -a "$tls_initializer"
docker rm "$tls_initializer" >/dev/null
tls_initializer=""
container=$(docker run -d --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user 10001:10001 --memory 1g \
  --tmpfs /tmp:rw,nosuid,nodev,size=128m,mode=1777 \
  --tmpfs /var/lib/codex:rw,nosuid,nodev,size=128m,mode=0700,uid=10001,gid=10001 \
  --tmpfs /var/lib/codex-runtime:rw,nosuid,nodev,size=64m,mode=0700,uid=10001,gid=10001 \
  --tmpfs /run/codex:rw,nosuid,nodev,size=1m,mode=0700,uid=10001,gid=10001 \
  -e CODEX_SQLITE_HOME=/var/lib/codex-runtime \
  --mount "type=bind,src=$PWD/scripts/ci,dst=/opt/router-smoke,readonly" \
  --mount "type=volume,src=$tls_volume,dst=/run/smoke-tls,readonly" \
  --entrypoint node "$image" /opt/router-smoke/smoke-codex.cjs "$version")
# Test the pinned CLI against an offline model fixture.
# Wait is bounded even if a child fails to exit or its protocol stops responding.
if ! timeout 75 docker wait "$container" > "$fixture_directory/status"; then
  echo "Codex native smoke exceeded 75 seconds" >&2
  exit 1
fi
docker logs "$container"
[[ $(cat "$fixture_directory/status") = 0 ]]
echo "Codex $actual_version on $architecture passed native lifecycle and Fleet command contracts"
docker run --rm --network none --read-only --cap-drop ALL \
  --tmpfs /run/codex:rw,nosuid,nodev,mode=0700,uid=10001,gid=10001 \
  --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
  --mount "type=bind,src=$PWD/scripts/ci,dst=/smoke,readonly" \
  --mount "type=volume,src=$tls_volume,dst=/run/smoke-tls,readonly" \
  --entrypoint /opt/codex/.venv/bin/python "$image" /smoke/http-smoke.py
docker run --rm --network none --read-only --cap-drop ALL \
  --tmpfs /run/codex:rw,mode=0700,uid=10001,gid=10001 \
  --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
  --tmpfs /var/lib/codex:rw,mode=0700,uid=10001,gid=10001 \
  --mount "type=bind,src=$PWD/scripts/ci,dst=/smoke,readonly" \
  --mount "type=volume,src=$tls_volume,dst=/run/smoke-tls,readonly" \
  --entrypoint /opt/codex/.venv/bin/python "$image" /smoke/router-smoke.py
docker rm "$container" >/dev/null
container=""
container=$(docker run -d --network none --cap-drop ALL \
  -e CODEX_HOME=/tmp/auth -e HOME=/tmp/user \
  -e WARDN_HUB_CODEX_APP_SERVER_AUTH_TOKEN="$(openssl rand -hex 32)" \
  --mount "type=bind,src=$PWD/scripts/ci,dst=/smoke,readonly" \
  --entrypoint sh "$image" -ec '
    mkdir -p "$CODEX_HOME"
    printf "%s" "{\"OPENAI_API_KEY\":\"sk-test-synthetic\"}" > "$CODEX_HOME/auth.json"
    exec /usr/local/bin/codex-app-server-wrapper')
for _ in {1..30}; do
  if docker exec "$container" nc -z 127.0.0.1 41237; then break; fi
  sleep 1
done
timeout 15 docker exec "$container" node /smoke/wardn-smoke.cjs
echo "Wardn bearer authentication and initialize passed"
