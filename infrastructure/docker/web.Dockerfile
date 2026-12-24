# BugClone Web UI image (Next.js standalone output of apps/web, port 7461).
#
# Build from the repository root (per-Dockerfile ignore file: web.Dockerfile.dockerignore):
#   docker build -f infrastructure/docker/web.Dockerfile -t bugclone/web:dev .
#
# Requirements on apps/web: `output: "standalone"` in next.config (decision register GAP-02) and a
# committed pnpm-lock.yaml (installs are frozen for reproducibility, NFR-26).

ARG NODE_IMAGE=node:24.24.0-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6

# ---------------------------------------------------------------------------- build
FROM ${NODE_IMAGE} AS build
ENV PNPM_HOME=/pnpm \
    NEXT_TELEMETRY_DISABLED=1 \
    CI=1
ENV PATH=$PNPM_HOME:$PATH
WORKDIR /src
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
COPY apps/web ./apps/web
COPY apps/capture-extension ./apps/capture-extension
COPY packages/sdk-typescript ./packages/sdk-typescript
COPY packages/browser-runner ./packages/browser-runner
COPY schemas ./schemas
RUN corepack enable \
    && corepack prepare pnpm@10.34.10 --activate \
    && pnpm install --frozen-lockfile --filter "./apps/web..."
RUN pnpm --filter "./apps/web..." run build
# Assemble the standalone server. Next.js places server.js either at the standalone root or, in a
# monorepo with outputFileTracingRoot at the workspace root, under apps/web/.
RUN set -eu; \
    if [ ! -d apps/web/.next/standalone ]; then \
      echo "apps/web/.next/standalone missing: set output: 'standalone' in apps/web/next.config" >&2; exit 1; \
    fi; \
    mkdir -p /out; \
    cp -a apps/web/.next/standalone/. /out/; \
    if [ -f /out/apps/web/server.js ]; then app=apps/web; else app=.; fi; \
    test -f "/out/$app/server.js"; \
    mkdir -p "/out/$app/.next"; \
    cp -a apps/web/.next/static "/out/$app/.next/static"; \
    if [ -d apps/web/public ]; then cp -a apps/web/public "/out/$app/public"; fi; \
    ln -s "$app/server.js" /out/bugclone-web-server.js
# sharp and its prebuilt libvips (LGPL-3.0-or-later) are traced in as an optional dependency of
# next. Image optimisation is off (images.unoptimized), so they are removed, and the build fails if
# a libvips package is still there (NFR-30).
RUN set -eu; \
    find /out \( -name 'sharp@*' -o -name '@img+sharp*' \) -prune -exec rm -rf {} +; \
    find /out -xtype l -delete; \
    if find /out -name 'sharp-libvips*' | grep -q .; then echo "libvips left in the standalone output" >&2; exit 1; fi

# ---------------------------------------------------------------------------- runtime
FROM ${NODE_IMAGE} AS runtime
LABEL org.opencontainers.image.title="bugclone-web" \
      org.opencontainers.image.description="BugClone Web UI" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="0.9.0"
# Pending Debian security updates (NFR-26 image scan gate). The server runs `node` only, so the npm
# CLI and corepack of the base image are removed with their bundled packages (NFR-26).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=7461 \
    HOSTNAME=0.0.0.0 \
    BUGCLONE_API_URL=http://api:7460
WORKDIR /app
COPY --from=build --chown=root:root /out /app
USER node:node
EXPOSE 7461
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:7461/').then(r=>process.exit(r.status<500?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "/app/bugclone-web-server.js"]
