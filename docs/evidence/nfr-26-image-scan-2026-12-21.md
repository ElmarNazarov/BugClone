# Evidence: container image vulnerability scan (NFR-26), 2026-12-21

**Report committed** 2026-12-21

> **Automated agent inspection, pending maintainer acceptance.** This document records what an
> automated agent ran and saw. It is not a maintainer approval and it does not edit
> `specs/requirements.yaml`. Result: **fail**. Every product image except `browser-runner` has
> at least one CRITICAL finding in its OS packages, so the new image gate does not pass on the
> current tree. NFR-26 is **not** shown to pass.

| Field | Value |
|---|---|
| Requirement | NFR-26 (release CVE scan, no unmitigated critical vulnerability in shipped dependencies; signatures and SBOM) |
| Closes scope gap | "OS packages in container base images" of [nfr-26-cve-scan-2026-12-21.md](nfr-26-cve-scan-2026-12-21.md) |
| Run at | 2026-12-21, about 11:20Z–11:24Z (Trivy database updated 2026-12-21T07:15:08Z) |
| Executed by | automated agent (NFR-26 image-scan task); not a maintainer review |
| Tree | branch `feat/nfr-26-image-scan-sbom` off `main` `2779338`; images built from this tree |
| Host | Windows 11 Pro 10.0.26300, Docker Desktop (engine 29.7.2, WSL 2) |
| Scanner | Trivy 0.77.0, `aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36`, vulnerability DB schema 2 |
| Build command | `uv run python scripts/dev/build_images.py --tag dev` (exit 0, all 9 images built) |
| Scan command | `uv run python scripts/dev/image_scan.py --tag dev --third-party` |
| Exit status | `1` (gate: CRITICAL findings in product images) |
| Raw output | [data/image-scan-2026-12-21/image-scan-summary.json](data/image-scan-2026-12-21/image-scan-summary.json): counts per image, every CRITICAL and HIGH finding with package, installed and fixed version |

On the reference host, Application Control blocks the worktree's own `.venv` interpreter, so both
scripts ran with the main checkout's virtual environment interpreter. That interpreter runs the
same code from this worktree. The per-image Trivy JSON and SARIF reports (57 MB in total) are not
committed. The command above recreates them in `build/image-scan/`, and the `image-scan` workflow
uploads them as an artifact.

## How the scan ran

* Each product image (`bugclone/<name>:dev`) was exported with `docker save`. Trivy read the
  archive in a throwaway `bctest-trivy-*` container with `--network none`, `--skip-db-update` and
  `--offline-scan`. The Docker socket was not mounted into the scanner.
* The vulnerability database was downloaded once into `build/trivy-cache/` (git-ignored).
* The third-party images pinned in `infrastructure/compose/` were scanned from their registry
  (`--image-src remote`). Their findings are reported only and do not fail the gate.
* Scanners: `vuln` only (OS packages and language packages found in the image). Secret and
  misconfiguration scanning were not part of this run.
* All `bctest-` containers were removed (`--rm` plus `docker rm --force` after each run).

## Product images

| Image | Kind | OS | CRITICAL | HIGH | MEDIUM | LOW | UNKNOWN |
|---|---|---|---:|---:|---:|---:|---:|
| api | product | debian 12.13 | 6 | 140 | 301 | 205 | 25 |
| browser-runner | product | ubuntu 24.04 | 0 | 24 | 925 | 51 | 0 |
| engine | product | debian 13.2 | 5 | 119 | 213 | 161 | 22 |
| fault-proxy | product | debian 12.13 | 9 | 129 | 256 | 159 | 27 |
| mcp | product | debian 12.13 | 9 | 129 | 256 | 159 | 27 |
| media-tools | product | debian 13.2 | 8 | 162 | 634 | 370 | 259 |
| runner | product | debian 12.13 | 9 | 129 | 261 | 160 | 27 |
| web | product | debian 12.15 | 1 | 31 | 110 | 89 | 10 |
| worker | product | debian 13.3 | 6 | 194 | 711 | 424 | 261 |
| **Total** | | | **53** | **1057** | **3667** | **1778** | **658** |

Image IDs scanned: `bugclone/api:dev` `f7d8241bcca3`, `bugclone/browser-runner:dev` `67fd8ef56cde`, `bugclone/engine:dev` `c593ea20908c`, `bugclone/fault-proxy:dev` `ea13519f4394`, `bugclone/mcp:dev` `cbcd7c745772`, `bugclone/media-tools:dev` `32d1deaac868`, `bugclone/runner:dev` `e03aa83c5ee3`, `bugclone/web:dev` `2e88368a4249`, `bugclone/worker:dev` `44c4d072a806`.

Counts are per finding as Trivy reports them: one CVE in two packages, for example `libssl3` and
`openssl`, counts twice.

### CRITICAL findings in product images

| CVE | Package and installed version | Status | Fixed version | Images |
|---|---|---|---|---|
| CVE-2023-45853 | zlib1g 1:1.2.13.dfsg-1 | will_not_fix | none | api, fault-proxy, mcp, runner |
| CVE-2023-45853 | zlib1g 1:1.2.13.dfsg-1+deb12u1 | will_not_fix | none | web |
| CVE-2025-7458 | libsqlite3-0 3.40.1-2+deb12u2 | affected | none | api, fault-proxy, mcp, runner |
| CVE-2026-115490 | libmbedcrypto16 3.6.6-0.1~deb13u1 | affected | none | media-tools, worker |
| CVE-2026-116375 | libmbedcrypto16 3.6.6-0.1~deb13u1 | affected | none | media-tools, worker |
| CVE-2026-13221 | perl-base 5.36.0-7+deb12u3 | fixed | 5.36.0-7+deb12u4 | fault-proxy, mcp, runner |
| CVE-2026-13221 | perl-base 5.40.1-6 | fixed | 5.40.1-6+deb13u1 | engine, media-tools |
| CVE-2026-31789 | libssl3 3.0.18-1~deb12u2 | fixed | 3.0.19-1~deb12u2 | api, fault-proxy, mcp, runner |
| CVE-2026-31789 | libssl3t64 3.5.4-1~deb13u1 | fixed | 3.5.5-1~deb13u2 | engine, media-tools |
| CVE-2026-31789 | libssl3t64 3.5.4-1~deb13u2 | fixed | 3.5.5-1~deb13u2 | worker |
| CVE-2026-31789 | openssl 3.0.18-1~deb12u2 | fixed | 3.0.19-1~deb12u2 | api, fault-proxy, mcp, runner |
| CVE-2026-31789 | openssl 3.5.4-1~deb13u2 | fixed | 3.5.5-1~deb13u2 | worker |
| CVE-2026-31789 | openssl-provider-legacy 3.5.4-1~deb13u1 | fixed | 3.5.5-1~deb13u2 | engine, media-tools |
| CVE-2026-31789 | openssl-provider-legacy 3.5.4-1~deb13u2 | fixed | 3.5.5-1~deb13u2 | worker |
| CVE-2026-33845 | libgnutls30 3.7.9-2+deb12u6 | fixed | 3.7.9-2+deb12u7 | api, fault-proxy, mcp, runner |
| CVE-2026-42010 | libgnutls30 3.7.9-2+deb12u6 | fixed | 3.7.9-2+deb12u7 | api, fault-proxy, mcp, runner |
| CVE-2026-42496 | perl-base 5.36.0-7+deb12u3 | fixed | 5.36.0-7+deb12u4 | fault-proxy, mcp, runner |
| CVE-2026-42496 | perl-base 5.40.1-6 | fixed | 5.40.1-6+deb13u1 | engine, media-tools |
| CVE-2026-6653 | libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 | affected | none | media-tools, worker |
| CVE-2026-8376 | perl-base 5.36.0-7+deb12u3 | fixed | 5.36.0-7+deb12u4 | fault-proxy, mcp, runner |
| CVE-2026-8376 | perl-base 5.40.1-6 | fixed | 5.40.1-6+deb13u1 | engine, media-tools |

What the findings show:

* **Fixed upstream, stale base layers.** Most findings (`openssl`/`libssl3`, `libgnutls30`,
  `perl-base`) have a fixed Debian package. The base images are pinned to point releases
  (`python:3.12.12-slim-bookworm`, `python:3.12.12-slim-trixie`, `debian:13.2-slim`,
  `node:24.24.0-bookworm-slim`) whose layers predate those security updates. Bumping the pins to
  current point releases or digests, or running the distribution's security upgrade in the
  Dockerfiles, would remove them. Not done here: it changes every product image and needs its own
  rebuild and test run.
* **No fix available.** `zlib1g` CVE-2023-45853 (Debian status `will_not_fix`: the vulnerable
  minizip code is not in the shipped library), `libsqlite3-0` CVE-2025-7458, `libmbedcrypto16`
  CVE-2026-115490 and CVE-2026-116375, and `libxml2` CVE-2026-6653 have no fixed package. Under
  NFR-26 these need a mitigation, such as removing the package or switching the base image, or a
  documented maintainer risk decision.
* **`browser-runner`** (Playwright on Ubuntu 24.04) has no CRITICAL finding and 24 HIGH findings.

## Third-party images (report-only)

| Image | Kind | OS | CRITICAL | HIGH | MEDIUM | LOW | UNKNOWN |
|---|---|---|---:|---:|---:|---:|---:|
| third-party--caddy-2.11.9 | third-party | alpine 3.24.4 | 0 | 24 | 24 | 13 | 1 |
| third-party--grafana-grafana-12.4.17 | third-party | alpine 3.24.4 | 0 | 33 | 17 | 13 | 1 |
| third-party--otel-opentelemetry-collector-contrib-0.167.0 | third-party | n/a (no OS package database) | 0 | 0 | 0 | 0 | 0 |
| third-party--postgres-16.16-alpine | third-party | alpine 3.25.1 | 1 | 33 | 37 | 7 | 1 |
| third-party--prom-prometheus-v3.17.0 | third-party | n/a (no OS package database) | 0 | 16 | 0 | 0 | 0 |
| third-party--temporalio-auto-setup-1.29.7 | third-party | alpine 3.23.4 | 4 | 261 | 225 | 113 | 7 |
| third-party--temporalio-ui-2.61.0 | third-party | alpine 3.24.4 | 0 | 18 | 6 | 3 | 2 |

Third-party CRITICAL findings: `postgres:16.16-alpine` (Go `stdlib` 1.24.6, CVE-2025-68121, fixed
in 1.24.13) and `temporalio/auto-setup:1.29.7` (`brotli-libs`, `labstack/echo`, `grpc`; all with
fixed versions). The project can only bump these pins.

## What this run does not cover

* **Signatures and SBOM.** This branch adds them to `release.yml` (syft SPDX and CycloneDX SBOMs,
  keyless cosign signing and attestation on tag pushes). They take effect only in GitHub Actions on
  a tag push. They were **not** executed on this host, because keyless signing needs the GitHub OIDC
  token. No signed release exists yet.
* **Compose and Helm runtime images** that are not in compose, such as the Helm chart's optional
  evaluation PostgreSQL, unless they use the same pinned reference.
* `examples/` demo images (fictional, never shipped).

## Decisions for the maintainer

1. Accept or reject this record as NFR-26 evidence for the image-scan part. Record the entry in
   `specs/requirements.yaml` with `scripts/spec/record_evidence.py`; this agent did not edit
   that file.
2. Decide how to remediate the CRITICAL findings: bump the base-image pins, add a security upgrade
   step to the Dockerfiles, or approve documented risks for the unfixed packages. Until then the
   `image-scan` workflow and the release `sbom` job fail on purpose.
3. Decide whether CRITICAL findings in third-party compose images should also fail the gate.
   Currently they are report-only.
