# Demo API (Express + PostgreSQL). Pinned base image, locked dependencies, non-root runtime user.
FROM node:24.19.0-alpine3.24

ENV NODE_ENV=production \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false

WORKDIR /srv
COPY package.json package-lock.json ./
# `npm ping` fails within seconds when the build has no network (BugClone builds offline first and
# asks for dependency egress only when that fails); `npm ci` alone retries every package for minutes.
RUN npm ping --fetch-retries=0 --fetch-timeout=15000 \
    && npm ci --omit=dev --ignore-scripts \
    && npm cache clean --force
COPY openapi.json ./
COPY src ./src

USER node
EXPOSE 3000
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=20 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/healthz').then((r) => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]
CMD ["node", "src/server.js"]
