FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
# Build from the repository root; keep npm out of the runtime.
FROM node:26.15.1-alpine3.24@sha256:dd6f241b9c59c6b93629e3b597f4581a834bce342b9834a68cd6cb264abe113f AS builder
WORKDIR /opt/codex
COPY backend/package.json backend/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

FROM node:26.15.1-alpine3.24@sha256:dd6f241b9c59c6b93629e3b597f4581a834bce342b9834a68cd6cb264abe113f AS web
WORKDIR /frontend
ENV NEXT_TELEMETRY_DISABLED=1
COPY frontend/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY frontend/next.config.ts frontend/tsconfig.json ./
COPY frontend/src/ ./src/
RUN npm run build

FROM alpine:3.24@sha256:71e9b7bae160ba167fa17414401b94cbcdaf3c32feeab9298bd794a2a0614c35
ARG APP_VERSION=dev
LABEL org.opencontainers.image.version=$APP_VERSION
RUN apk upgrade --no-cache && apk add --no-cache ca-certificates font-dejavu libpq libatomic libstdc++ bubblewrap python3 git curl jq ripgrep tini tzdata \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && addgroup -S -g 10001 codex \
    && adduser -S -D -H -u 10001 -G codex codex \
    && mkdir -p /var/lib/codex /run/codex /workspace /usr/local/bin \
    && chown -R codex:codex /var/lib/codex /run/codex /workspace \
    && chmod 700 /run/codex \
    && ln -s /usr/local/lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex
COPY --from=builder /usr/local/bin/node /usr/local/bin/node
RUN node --version && node -e 'require("node:crypto"); require("node:tls")'
COPY --from=builder /opt/codex/node_modules/@openai /usr/local/lib/node_modules/@openai
ENV CODEX_HOME=/var/lib/codex
COPY backend/pyproject.toml backend/uv.lock /opt/codex/
RUN --mount=from=uv,source=/uv,target=/uv cd /opt/codex && /uv sync --locked --no-dev --no-install-project --python /usr/bin/python3 --no-cache
ENV PYTHONDONTWRITEBYTECODE=1
COPY backend/runtime/ /opt/codex/
COPY catalog/ /opt/codex/catalog/
ENV CATALOG_DIRECTORY=/opt/codex/catalog
COPY --from=web /frontend/out/ /opt/codex/web/
RUN chmod 755 /opt/codex/manage.py /opt/codex/catalog.py && ln -s /opt/codex/manage.py /usr/local/bin/router-admin && ln -s /opt/codex/catalog.py /usr/local/bin/router-models && codex --version
WORKDIR /workspace
USER 10001:10001
ENTRYPOINT ["sh", "/opt/codex/entrypoint.sh"]
CMD ["router"]
