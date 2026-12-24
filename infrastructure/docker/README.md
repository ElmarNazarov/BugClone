# infrastructure/docker: control-plane images

Built from the repository root by `just build-images` (`scripts/dev/build_images.py`) as
`bugclone/<name>:dev`. Every base image is pinned by tag, and every runtime stage runs as a
non-root user and has a `HEALTHCHECK`.

| Image | Dockerfile | Runtime user | Health probe |
|---|---|---|---|
| `bugclone/api` | `api.Dockerfile` (`bugclone-api` from `uv sync --locked`) | `bugclone` (10001) | `healthcheck.py api`: `GET /healthz` answers 200 |
| `bugclone/worker` | `worker.Dockerfile` (`bugclone-orchestrator`, `bugclone-discovery`, the Rust `bugclone-engine`, Docker CLI with Compose and Buildx, git, ffmpeg, tesseract) | `bugclone` (10001) | `healthcheck.py worker`: the executor's metrics registry answers on 127.0.0.1:9464 and serves `bugclone_queue_depth` |
| `bugclone/mcp` | `mcp.Dockerfile` (`bugclone-mcp`) | `bugclone` (10001) | `healthcheck.py mcp`: `/mcp` answers below 500 |
| `bugclone/web` | `web.Dockerfile` (Next.js standalone output) | `node` | `fetch('/')` answers below 500 |

The sandbox images (`runner`, `browser-runner`) live in `infrastructure/runner-images`, and the
engine image lives in `packages/engine-rs`.

## Helper scripts copied into the images

* `healthcheck.py` (api, worker, mcp) uses the standard library only. It exits 0 when healthy,
  1 when unhealthy and 2 on a usage error, and it prints no response bodies.
* `operator_token.py` (api) mints a personal operator token over loopback with the bootstrap token
  from `$BUGCLONE_HOME/token`. `scripts/dev/stack.py token` runs it through `docker compose exec`.
  It prints `{"id", "token", "expires_at", "scopes"}` as JSON, and only an error code on failure.

## Decisions

1. **The worker image carries the engine and the media tools.** Fixture reduction and the
   deterministic oracle need `bugclone-engine`, which is built in a Rust stage and copied in as
   `BUGCLONE_ENGINE_BIN`. Media evidence needs ffmpeg and tesseract. `BUGCLONE_MEDIA_IMAGE`
   (`bugclone/media-tools:dev`) remains the fallback when a tool is missing.
2. **The Docker CLI comes from the pinned `docker:29.10.2-cli` image** (by index digest, with the
   Compose v5.8.1 and Buildx v0.39.1 plugins; kubectl v1.36.8 is downloaded with a checksum). It is used only to talk to the socket that `compose.local.yaml` mounts into this
   service, or to a remote runner host in team mode. `DOCKER_CONFIG=/tmp/.docker` keeps the CLI
   state off the read-only root filesystem.
3. **Worker health is its metrics endpoint.** The worker has no HTTP API. Its Prometheus registry
   is served from the same event loop that claims jobs, so the endpoint answers only while the
   worker is alive. By default it binds to 127.0.0.1; the observability overlay opens it to the
   compose network.
4. **All Debian-based images use trixie (Debian 13).** The engine is built in
   `rust:1.92-slim-trixie`, and the worker runtime must ship the same glibc. Since the NFR-26 image
   scan, the API, MCP, runner and fault-proxy images use `python:3.12.16-slim-trixie` too, the Web
   UI uses `node:24.24.0-trixie-slim`, and the engine and media-tools images use `debian:13.8-slim`.
   Bookworm carried CRITICAL findings without a fix (zlib1g CVE-2023-45853, libsqlite3-0
   CVE-2025-7458) that trixie does not have.
5. **Base images are pinned by tag and digest, and every runtime stage applies pending Debian
   security updates** (`apt-get -y upgrade --no-install-recommends`, apt lists removed in the same
   layer). `scripts/dev/image_scan.py` and the `image-scan` workflow check the result (NFR-26).
