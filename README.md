# AI Router

Self-host a FastAPI gateway for local models, hosted OpenAI-compatible APIs and pooled Codex accounts. Applications use a project token and a model alias. The operator chooses the exact destination. A request never fails over to a different provider or gets replayed by the router.

| Endpoint | Purpose |
| --- | --- |
| `GET /v1/models` | List the project's configured aliases without calling any provider |
| `POST /v1/chat/completions` | Text chat with JSON or Server-Sent Events over HTTPS |
| `wss://HOST:4501/` | Optional native Codex RPC for explicitly trusted projects |

## Local-only quick start

Start an OpenAI-compatible model server reachable from the router container. [router.local.toml](router.local.toml) assumes Ollama on the Docker host with `llama3.2` installed. A listener bound only to the host loopback may be unreachable from Docker. Use a private bridge or an internal DNS name and firewall the inference server. Change the model and base URL as needed. This configuration starts no Codex workers and sends no requests to hosted APIs.

From a fresh checkout, create the configuration, a project token and a development certificate. The container runs as UID and GID 10001.

```sh
umask 077
mkdir private
cp router.local.toml private/router.toml
openssl rand -hex 32 > private/app.token
openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=localhost \
  -addext subjectAltName=DNS:localhost -keyout private/tls.key -out private/tls.crt
sudo chgrp -R 10001 private
chmod 750 private
chmod 640 private/*
docker compose up --build -d --wait
```

With the development dependencies installed, use the official OpenAI client. Listing models checks access. The chat request runs inference on the configured model.

```python
from pathlib import Path
import os
from openai import OpenAI

os.environ["SSL_CERT_FILE"] = str(Path("private/tls.crt").resolve())
client = OpenAI(base_url="https://localhost:4501/v1",
                api_key=Path("private/app.token").read_text().strip(), max_retries=0)
print([model.id for model in client.models.list()])
reply = client.chat.completions.create(
    model="local", messages=[{"role": "user", "content": "Say hello."}]
)
print(reply.choices[0].message.content)
```

## Add providers and projects

See [router.example.toml](router.example.toml) for a mixed deployment. Each `providers.NAME` table supplies a base URL ending in the provider's API prefix. The router appends `/chat/completions`. The `models` map translates public aliases to exact upstream IDs. Aliases must be globally unique. List each project's allowed aliases explicitly. Restart the router after configuration or secret rotation.

* Use HTTPS and a mounted `api_key_file` for hosted providers. Set `ca_file` to trust an internal CA. Only the upstream key is sent to that provider. Project credentials, arbitrary headers, cookies and query parameters stay local. Redirects and environment proxy discovery are disabled.
* `allow_private_http = true` permits keyless plaintext to local addresses and internal names. This checks the configured hostname, without verifying DNS answers. Control DNS and egress at the network layer. Prefer HTTPS wherever possible.
* For OpenAI use `https://api.openai.com/v1`. For Gemini use `https://generativelanguage.googleapis.com/v1beta/openai`. Select a compatible model and the provider's `token_field` (`max_tokens` by default or `max_completion_tokens`). Requests to hosted aliases send prompts and conversation history off your infrastructure and may incur charges.
* Set `requests_per_minute` and `concurrency` per project for Chat Completions. Limits are per process and default to 60 and 4. Provider concurrency defaults to 8. Requests are capped at 1 MiB, responses at 8 MiB. Project `max_tokens` caps the output limit requested from HTTP providers. This is not a monetary budget.
* Compatible HTTP providers receive text messages, structured output options, sampling controls and function tool definitions. Tool calls pass back to the client for execution. The router never executes them. Unsupported fields, images, audio and client-selected endpoints are rejected. Provider errors are sanitized. Validate upstream feature support before authorizing a model.
* `codex_models` maps aliases to Codex model IDs. Codex chat supports text history, developer/system instructions, reasoning effort, JSON Schema output and SSE. History becomes a transcript in a new ephemeral thread. The adapter denies filesystem and network tools and checks the resulting permission profile before requesting work. It rejects unsupported options including function tools, sampling parameters and explicit token limits. The CLI has no per-turn output token cap. SSE emits final-answer deltas when identified or the completed answer otherwise.
* `codex = true` grants separate native WebSocket access including account information and thread configuration. It bypasses HTTP model and rate limits. Leave it off for ordinary applications. Treat these clients as trusted operators. Use separate deployments for different trust boundaries.

## Codex accounts

Use the mixed example for subscriptions. Generate one random token per configured project, mount each file read-only and ensure GID 10001 has read access. For the example accounts, run these commands with the main service stopped.

```sh
docker compose run --rm router device-login primary
docker compose run --rm router device-login secondary
docker compose up -d --wait
```

Complete the device flow for each ChatGPT account. Sign in before starting the service or stop it before rotating a login. The named volume holds one home per account under `/var/lib/codex/NAME` and a shared reset ledger. Preserve the volume across upgrades. Each client trusts the certificate issuer and sends its own `Authorization: Bearer TOKEN` header. Never give a client the server key, another project's token or the account volume.

## Routing and cost

* Every project authorized for Codex shares the full pool unless its server-side project entry sets `pin = "primary"`. A pin never falls back. Use a distinct token of at least 32 characters per project.
* Select the least connected available account and break ties by least recent assignment. Quota reads are cached for up to 20 seconds and invalidated by limit notifications. If all are exhausted, native connections can still inspect limits. Chat requests return 503 when no eligible account has capacity after the reset checks. An unknown quota is excluded from selection and blocks automatic spending. If no account is usable the handshake returns 503.
* The default `auth = "chatgpt"` keeps subscription credentials in the account home. Set `api_key_file` to a mounted secret and `auth = "api"` to use a separately billed key instead. The CLI reads the key from stdin into a disposable home, preserving the subscription login. Restart to switch. **An active API account is available to every unpinned Codex project and can incur charges immediately.** API mode checks local login type, not remaining API budget. There is no implicit switch between credential types.
* Automatic earned resets are enabled in the example. Only a Codex chat request or a native `turn/start` with input can trigger redemption. Every eligible account must report exhaustion on fresh reads, all exhausted windows must be more than one hour from reset, and the selected account must have at least two earned credits. A pin narrows this check to the pinned account. An API account in the eligible pool blocks redemption. Set `auto_reset = false` to disable it.
* SQLite reserves one attempt per subscription per rolling 24 hours before sending a UUID idempotency key. Unknown identity, missing quota data or missing reset time blocks spending. Timeouts and unsuccessful attempts count against the budget. Outcomes are recorded in `resets.sqlite` and the router reads limits again. Run a single replica and avoid competing reset automation. External credit spending cannot be locked by this service.
## Deployment and migration

Use `kubectl kustomize deploy` to render the Kubernetes base. Supply a `codex-router` Secret with the same file names as the private directory through your secret manager. Use a certificate valid for the Service DNS name. Restrict ingress to trusted workloads. Only port 4501 is in the Service. Port 4502 serves `GET /readyz` for process readiness, which does not guarantee a paid request can succeed.

Pin a published image digest in the Fleet overlay. Use the same image and PVC with the `device-login NAME` argument in an interactive one-off container while the Deployment is stopped. Keep one writer with Recreate strategy. Size the scratch volume and memory for the configured account count. Account SQLite logs use per-account scratch directories and periodic retention. The state PVC contains credentials and reset history. Back it up securely.

| Consumer | Endpoint setting | Project token setting |
| --- | --- | --- |
| DevFeed | DEVFEED_CODEX_APP_SERVER_URL | DEVFEED_CODEX_AUTH_TOKEN |
| HardwareToday | DEVFEED_CODEX_APP_SERVER_URL | DEVFEED_CODEX_AUTH_TOKEN |
| Wardn Hub | WARDN_HUB_CODEX_APP_SERVER_URL | WARDN_HUB_CODEX_APP_SERVER_AUTH_TOKEN |

Publish and verify the router first. Configure CA trust, network policies and tokens per consumer. Validate initialize, model access, quota reads and one controlled turn before retiring that project's old Deployment. Sign in centrally. DevFeed and Wardn still use native WebSocket RPC for their application-specific operations. Account status and quota describe the selected connection only. Client-side quota pauses can prevent a turn from reaching the automatic reset gate. Preserve old PVCs and the paused Wardn replica count. Roll back with the old endpoint, token and image digest.

DevFeed Compose no longer includes a server or Unix socket. Set its remote WSS endpoint and project token. Wardn's legacy port 41237 wrapper is available only by explicit command override. Keep it isolated while migrating.

## Tests and upgrades

```sh
uv sync --locked --python 3.14
uv run pytest
uv run ruff check runtime tests scripts
npm test
docker build -t ai-router:local .
bash scripts/ci/smoke-codex.sh ai-router:local amd64 0.1.0
```

Use the native architecture for smoke tests. Fixtures run with networking disabled, synthetic credentials and a mock model. The tests exercise actual CLI initialization, thread lifecycle, TLS, HTTP-only routing, Codex Chat Completions, streaming, Wardn authentication, API login, SQLite retention and the protected RPCs. Reset tests use fake quota responses only.

Update the exact CLI dependency and npm lock with `npm install --save-exact --package-lock-only @openai/codex@VERSION`. Update Python through `uv lock --upgrade`. Verify the generated CLI schema and run both native image jobs before promotion. Bump the image version in package.json, package-lock.json and pyproject.toml, refresh uv.lock, update the deployment tag, and publish a matching v-prefixed GitHub release. CI uses the shared image workflow for native AMD64 and ARM64 smoke, SBOM generation, strict scanning and publication. Keep the deployed digest pinned until acceptance.

The [Codex app-server protocol](https://learn.chatgpt.com/docs/app-server) labels WebSockets experimental. The [0.179.0 release](https://github.com/openai/codex/releases/tag/rust-v0.179.0) is the initial baseline. Recheck the account schema, quota windows and earned-reset outcomes on each upgrade.
