# syntax=docker/dockerfile:1.7
#
# bugclone/browser-runner — Playwright executor for BugClone UiActions.
#
# Build context = repository root:
#   docker build -f infrastructure/runner-images/browser-runner/Dockerfile -t bugclone/browser-runner:dev .
#
# The base image tag is pinned to the exact playwright-core version in
# packages/browser-runner/package.json so the bundled Chromium/Firefox/WebKit builds match the
# protocol the library speaks (digest pinning happens in release, Master spec §5.3).
#
# Runtime contract (implementation guide §6): reads /in/ui-plan.json, writes /out/ui-result.json and
# screenshots under the plan's artifacts_dir (default /out/artifacts). Runs as uid/gid 10001 - the
# same unprivileged user as the runner image, so the launcher starts every executor with
# `--user 10001:10001`. HOME points into /tmp, so with a read-only root filesystem a single writable
# tmpfs at /tmp is enough for all three engines (Firefox needs a writable HOME). /in is root-owned
# (read-only for the runner), /out is owned by 10001.

ARG PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright:v1.66.1-noble

# ------------------------------------------------------------------------------------------ base
# Chrome for Testing reads managed policies from /etc/opt/chrome_for_testing/policies/managed. The
# directory is a symlink into the runner's writable HOME so the runner can exempt the plan's
# single-label service hosts (e.g. `web`, an HSTS-preloaded TLD) from forced HTTPS upgrades.
#
# fonts.conf is the fixed font profile for comparable screenshots (FP-07): the generic families map
# to the Liberation fonts of the base image, without hinting or sub-pixel anti-aliasing. The build
# fails if fontconfig does not resolve them as pinned.
FROM ${PLAYWRIGHT_IMAGE} AS base
COPY --chmod=0644 infrastructure/runner-images/browser-runner/fonts.conf /etc/fonts/conf.d/99-bugclone-fixed-fonts.conf
RUN groupadd --system --gid 10001 bugclone \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /tmp/bugclone \
         --shell /usr/sbin/nologin bugclone \
    && mkdir -p /etc/opt/chrome_for_testing/policies \
    && ln -s /tmp/bugclone/chromium-policies /etc/opt/chrome_for_testing/policies/managed \
    && test "$(fc-match --format '%{family[0]}' sans-serif)" = "Liberation Sans" \
    && test "$(fc-match --format '%{family[0]}' serif)" = "Liberation Serif" \
    && test "$(fc-match --format '%{family[0]}' monospace)" = "Liberation Mono"
ENV BUGCLONE_CHROMIUM_POLICY_DIR=/tmp/bugclone/chromium-policies

# ------------------------------------------------------------------------------------------ build
FROM base AS build
ENV NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
WORKDIR /opt/bugclone/packages/browser-runner
COPY packages/browser-runner/package.json ./
# Direct dependencies are pinned exactly in package.json; no lifecycle scripts are executed.
RUN npm install --ignore-scripts --no-package-lock
COPY packages/browser-runner/tsconfig.json packages/browser-runner/tsconfig.build.json \
     packages/browser-runner/vitest.config.ts packages/browser-runner/vitest.browsers.config.ts ./
COPY packages/browser-runner/src ./src
COPY packages/browser-runner/test ./test
RUN npx tsc -p tsconfig.build.json

# ------------------------------------------------------------------------------------------ test
# Real-browser suite (Chromium, Firefox, WebKit) + unit tests, run as the unprivileged user:
#   docker build --target test -t bctest-browser-runner-test:dev -f ... . && docker run --rm bctest-browser-runner-test:dev
FROM build AS test
COPY schemas /opt/bugclone/schemas
RUN chown -R 10001:10001 /opt/bugclone
ENV HOME=/tmp/bugclone
USER 10001:10001
CMD ["sh", "-c", "npx vitest run && npx vitest run --config vitest.browsers.config.ts"]

# ------------------------------------------------------------------------------------------ deps
# Production dependencies only, installed here so that the runtime stage needs no package manager.
FROM base AS deps
ENV NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
WORKDIR /opt/bugclone/browser-runner
COPY packages/browser-runner/package.json ./
RUN npm install --omit=dev --ignore-scripts --no-package-lock

# ------------------------------------------------------------------------------------------ runtime
FROM base AS runtime
LABEL org.opencontainers.image.title="bugclone/browser-runner" \
      org.opencontainers.image.description="BugClone Playwright UiAction executor (/in/ui-plan.json -> /out/ui-result.json)" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.bugclone.component="browser-runner" \
      org.bugclone.playwright-version="1.66.1"
ENV NODE_ENV=production \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
WORKDIR /opt/bugclone/browser-runner
COPY packages/browser-runner/package.json ./
COPY --from=deps /opt/bugclone/browser-runner/node_modules ./node_modules
# The executor runs `node` only: the npm CLI and corepack of the base image are removed with their
# bundled packages (NFR-26: npm's own `tar` carried HIGH findings with a fixed version). The build
# fails if either is still reachable.
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
        /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /root/.npm \
    && if command -v npm || command -v npx || command -v corepack; then echo "package manager left" >&2; exit 1; fi \
    && node --version \
    && mkdir -p /in /out/artifacts \
    && chmod 0755 /in \
    && chown -R 10001:10001 /out \
    && chmod 0750 /out /out/artifacts
COPY --from=build /opt/bugclone/packages/browser-runner/dist ./dist
# Set after the npm steps so that no root-owned files end up in the runtime HOME.
ENV HOME=/tmp/bugclone
USER 10001:10001
ENTRYPOINT ["node", "dist/cli.js"]
CMD ["--plan", "/in/ui-plan.json", "--out", "/out/ui-result.json"]
