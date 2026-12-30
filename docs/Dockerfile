FROM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33
WORKDIR /home/node
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN --mount=type=cache,target=/home/node/.npm,uid=1000,gid=1000 \
    npm ci --omit=dev --ignore-scripts --no-audit --no-fund
COPY --chown=node:node docusaurus.config.js sidebars.js ./
COPY --chown=node:node content/ ./content/
COPY --chown=node:node src/ ./src/
COPY --chown=node:node scripts/*.cjs ./scripts/
COPY --chown=node:node static/ ./static/
CMD ["npm", "start", "--", "--host", "0.0.0.0", "--port", "3000", "--no-open"]
