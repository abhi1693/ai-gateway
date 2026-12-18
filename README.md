# AI Router

One FastAPI router accepts authenticated WebSocket connections from trusted internal applications at `wss://HOST:4501/`. Each named account runs its own pinned Codex app-server on loopback. Each client connection gets one upstream connection for its entire lifetime. The router never replays a turn.

## Run locally

Use a dedicated host or container network. Each project needs its own random token. Create a private configuration directory and a short-lived localhost certificate for development.

```sh
umask 077
mkdir private
cp router.example.toml private/router.toml
for project in devfeed hardwaretoday wardn; do
  openssl rand -hex 32 > "private/$project.token"
done
openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=localhost \
  -addext subjectAltName=DNS:localhost -keyout private/tls.key -out private/tls.crt
sudo chgrp -R 10001 private
chmod 750 private
chmod 640 private/*
docker compose build
docker compose run --rm router device-login primary
docker compose run --rm router device-login secondary
docker compose up -d --wait
```

Complete the device flow for each ChatGPT account. Sign in before starting the service or stop it before rotating a login. The named volume holds one home per account under `/var/lib/codex/NAME` and a shared reset ledger. Preserve the volume across upgrades. Each client trusts the certificate issuer and sends its own `Authorization: Bearer TOKEN` header. Never give a client the server key, another project's token or the account volume.

## Routing and cost

* Every project shares the full pool unless its server-side project entry sets `pin = "primary"`. A pin never falls back. Use a distinct token of at least 32 characters per project.
* Select the least connected available account and break ties by least recent assignment. Quota reads are cached for up to 20 seconds and invalidated by limit notifications. If all are exhausted the connection can still inspect limits and attempt work. An unknown quota is excluded from selection and blocks automatic spending. If no account is usable the handshake returns 503.
* The default `auth = "chatgpt"` keeps subscription credentials in the account home. Set `api_key_file` to a mounted secret and `auth = "api"` to use a separately billed key instead. The CLI reads the key from stdin into a disposable home, preserving the subscription login. Restart to switch. **An active API account is available to every unpinned project and can incur charges immediately.** API mode checks local login type, not remaining API budget. There is no implicit switch between credential types.
* Automatic earned resets are enabled in the example. Only an incoming `turn/start` with input on a thread opened on that connection can trigger redemption. Every eligible account must report exhaustion on fresh reads, all exhausted windows must be more than one hour from reset, and the selected account must have at least two earned credits. A pin narrows this check to the pinned account. An API account in the eligible pool blocks redemption. Set `auto_reset = false` to disable it.
* SQLite reserves one attempt per subscription per rolling 24 hours before sending a UUID idempotency key. Unknown identity, missing quota data or missing reset time blocks spending. Timeouts and unsuccessful attempts count against the budget. Outcomes are recorded in `resets.sqlite` and the router reads limits again. Run a single replica and avoid competing reset automation. External credit spending cannot be locked by this service.
* The gateway allows analysis RPCs, blocks direct credit redemption and account changes, and checks thread ownership. Only connect mutually trusted applications. They share an OS identity and account metadata, can pass Codex thread configuration, and are not isolated tenants. Use separate deployments for different trust boundaries.

## Deployment and migration

Use `kubectl kustomize deploy` to render the Kubernetes base. Supply a `codex-router` Secret with the same file names as the private directory through your secret manager. Use a certificate valid for the Service DNS name. Restrict ingress to trusted workloads. Only port 4501 is in the Service. Port 4502 serves `GET /readyz` for process readiness, which does not guarantee a paid request can succeed.

Pin a published image digest in the Fleet overlay. Use the same image and PVC with the `device-login NAME` argument in an interactive one-off container while the Deployment is stopped. Keep one writer with Recreate strategy. Size the scratch volume and memory for the configured account count. Account SQLite logs use per-account scratch directories and periodic retention. The state PVC contains credentials and reset history. Back it up securely.

| Consumer | Endpoint setting | Project token setting |
| --- | --- | --- |
| DevFeed | DEVFEED_CODEX_APP_SERVER_URL | DEVFEED_CODEX_AUTH_TOKEN |
| HardwareToday | DEVFEED_CODEX_APP_SERVER_URL | DEVFEED_CODEX_AUTH_TOKEN |
| Wardn Hub | WARDN_HUB_CODEX_APP_SERVER_URL | WARDN_HUB_CODEX_APP_SERVER_AUTH_TOKEN |

Publish and verify the router first. Configure CA trust, network policies and tokens per consumer. Validate initialize, model access, quota reads and one controlled turn before retiring that project's old Deployment. DevFeed's existing Admin login is for standalone mode. Sign in centrally when pooling. Account status and quota describe the selected connection only. Client-side quota pauses can prevent a turn from reaching the automatic reset gate. Preserve old PVCs and the paused Wardn replica count. Roll back with the old endpoint, token and image digest.

For migration, the image's default command retains DevFeed's single-account Unix socket and optional TLS listener. Compose and Kubernetes explicitly pass `router` for pooling. The legacy Wardn wrapper path supports the old authenticated port 41237 only on an isolated network. Neither compatibility mode pools accounts. The retained scripts are for existing consumers until they switch to the router.

## Tests and upgrades

```sh
uv sync --locked --python 3.14
uv run pytest
uv run ruff check runtime tests scripts
npm test
docker build -t ai-router:local .
bash scripts/ci/smoke-codex.sh ai-router:local amd64 0.1.0
```

Use the native architecture for smoke tests. Fixtures run with networking disabled, synthetic credentials and a mock model. The tests exercise actual CLI initialization, thread lifecycle, TLS, socket health, both legacy contracts, API login, SQLite retention and the protected RPCs. Reset tests use fake quota responses only.

Update the exact CLI dependency and npm lock with `npm install --save-exact --package-lock-only @openai/codex@VERSION`. Update Python through `uv lock --upgrade`. Verify the generated CLI schema and run both native image jobs before promotion. Bump the image version in package.json, package-lock.json and pyproject.toml, refresh uv.lock, update the deployment tag, and publish a matching v-prefixed GitHub release. CI uses the shared image workflow for native AMD64 and ARM64 smoke, SBOM generation, strict scanning and publication. Keep the deployed digest pinned until acceptance.

The [Codex app-server protocol](https://learn.chatgpt.com/docs/app-server) labels WebSockets experimental. The [0.179.0 release](https://github.com/openai/codex/releases/tag/rust-v0.179.0) is the initial baseline. Recheck the account schema, quota windows and earned-reset outcomes on each upgrade.
