FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
# Build from the repository root; keep npm out of the runtime.
FROM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS codex-deps
WORKDIR /opt/codex
COPY backend/package.json backend/package-lock.json ./
RUN --mount=type=cache,id=ai-gateway-codex-npm,target=/root/.npm \
    npm ci --omit=dev --ignore-scripts --no-audit --no-fund

FROM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS web-build
WORKDIR /frontend
ENV NEXT_TELEMETRY_DISABLED=1
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,id=ai-gateway-web-npm,target=/root/.npm \
    npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/next.config.ts frontend/tsconfig.json ./
COPY frontend/src/ ./src/
RUN npm run build

FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
ARG APP_VERSION=dev
LABEL org.opencontainers.image.version=$APP_VERSION
RUN apk upgrade --no-cache \
    && apk add --no-cache \
        bubblewrap ca-certificates curl font-dejavu git jq libatomic libpq \
        libstdc++ python3 ripgrep 'sqlite-libs>=3.54.1-r2' tini tzdata \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && addgroup -S -g 10001 codex \
    && adduser -S -D -H -u 10001 -G codex codex \
    && mkdir -p /var/lib/codex /run/codex /workspace /usr/local/bin \
    && chown -R codex:codex /var/lib/codex /run/codex /workspace \
    && chmod 700 /run/codex \
    && ln -s /usr/local/lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex
COPY --from=codex-deps /usr/local/bin/node /usr/local/bin/node
RUN node --version && node -e 'require("node:crypto"); require("node:tls")'
COPY --from=codex-deps /opt/codex/node_modules/@openai /usr/local/lib/node_modules/@openai
ENV CODEX_HOME=/var/lib/codex
COPY backend/pyproject.toml backend/uv.lock /opt/codex/
WORKDIR /opt/codex
RUN --mount=from=uv,source=/uv,target=/uv \
    --mount=type=cache,id=ai-gateway-uv,target=/root/.cache/uv \
    /uv sync --locked --no-dev --no-install-project --python /usr/bin/python3
ENV PYTHONDONTWRITEBYTECODE=1
COPY backend/*.py backend/config.toml backend/codex-log-retention.cjs backend/entrypoint.sh /opt/codex/
COPY backend/api/ /opt/codex/api/
COPY backend/caching/ /opt/codex/caching/
COPY backend/catalog_sync/ /opt/codex/catalog_sync/
COPY backend/completion_pipeline/ /opt/codex/completion_pipeline/
COPY backend/concurrency/ /opt/codex/concurrency/
COPY backend/config/ /opt/codex/config/
COPY backend/costs/ /opt/codex/costs/
COPY backend/identity/ /opt/codex/identity/
COPY backend/inference/ /opt/codex/inference/
COPY backend/jobs/ /opt/codex/jobs/
COPY backend/media/ /opt/codex/media/
COPY backend/model_registry/ /opt/codex/model_registry/
COPY backend/models/ /opt/codex/models/
COPY backend/observability/ /opt/codex/observability/
COPY backend/price_feeds/ /opt/codex/price_feeds/
COPY backend/protocols/ /opt/codex/protocols/
COPY backend/providers/ /opt/codex/providers/
COPY backend/storage/ /opt/codex/storage/
COPY backend/migrations/ /opt/codex/migrations/
ENV MIGRATIONS_DIRECTORY=/opt/codex/migrations
COPY catalog/ /opt/codex/catalog/
ENV CATALOG_DIRECTORY=/opt/codex/catalog
COPY --from=web-build /frontend/out/ /opt/codex/web/
ENV WEB_DIRECTORY=/opt/codex/web
RUN chmod 755 /opt/codex/manage.py /opt/codex/catalog.py \
    && ln -s /opt/codex/manage.py /usr/local/bin/router-admin \
    && ln -s /opt/codex/catalog.py /usr/local/bin/router-models \
    && codex --version
WORKDIR /workspace
USER 10001:10001
ENTRYPOINT ["sh", "/opt/codex/entrypoint.sh"]
CMD ["router"]
