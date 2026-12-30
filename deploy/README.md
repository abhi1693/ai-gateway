# Deploy AI Gateway

For a new installation, follow the [Docker quick start](https://docs.wardnai.dev/api-gateway/). See [`.env.example`](../.env.example) for sign-in options and service settings.

## Upgrade an existing installation

Keep your existing `.env`, including `PGUSER`, `PGDATABASE`, database password and encryption key. Before moving the checkout, find the project name in `docker compose ls` and set `COMPOSE_PROJECT_NAME` to that name in `.env`. Compose uses it to find the existing PostgreSQL and account volumes. Volumes created with PostgreSQL 18 need a dump and restore. Set `AI_GATEWAY_IMAGE` if you use a custom image. The default local tag is `ai-gateway:local`.

## Networking and secrets

Loopback is the default. For LAN access, set `LAN_IP` and `OIDC_ADDITIONAL_ORIGINS=["http://192.168.1.101:4501"]` in `.env` using your actual LAN address. Create a local `compose.override.yaml` beside `compose.yaml`. Git ignores it and Docker Compose loads it automatically when you omit `COMPOSE_FILE` and `-f`.

```yaml
services:
  router:
    ports:
      - "${LAN_IP:?Set LAN_IP in .env}:4501:4501"
```

PostgreSQL stays on an internal network. HTTP exposes credentials, cookies and prompts to network observers. For untrusted networks terminate TLS at an HTTPS reverse proxy and configure the corresponding public origin. Some issuers reject LAN HTTP callbacks.

Do not commit `.env` or share rendered Compose output. Docker administrators can inspect container environment variables. Back up the database, encryption key and account volume separately. To migrate existing installations reuse the original database password and master key. Keep the database role and database name consistent with the existing installation. The local PostgreSQL startup script creates missing objects without changing existing role passwords.

## Kubernetes

From the repository root, render the Kubernetes base with `kubectl kustomize deploy`. Supply the same environment values via the `ai-gateway-env` Secret, with PGHOST pointing to the external PostgreSQL service. The migration init container waits for PostgreSQL. The router listens on port 4501. Internal port 4502 serves `/livez` for process liveness and `/readyz` for database schema and worker readiness. Pin the same image digest for the migration, router and metadata worker containers.

See the [monitoring runbook](monitoring/RUNBOOK.md) for alerts and troubleshooting.
