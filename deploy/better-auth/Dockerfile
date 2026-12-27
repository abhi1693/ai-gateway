FROM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS client
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
COPY public/auth.js ./auth.js
RUN ./node_modules/.bin/esbuild auth.js --bundle --minify --platform=browser --outfile=dist/auth.js

FROM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33
WORKDIR /service
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts && mkdir -p /data /run/gateway-auth && chown node:node /data /run/gateway-auth
COPY auth.mjs server.mjs ./
COPY public/ ./public/
COPY --from=client /build/dist/auth.js ./public/auth.js
USER node
ENV NODE_ENV=production
CMD ["node", "server.mjs"]
