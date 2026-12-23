# Evidence: container image vulnerability scan (NFR-26), 2026-12-21

**Report committed** 2026-12-21

> **Automated agent inspection, pending maintainer acceptance.** This document records what an
> automated agent ran and saw. It is not a maintainer approval and it does not edit
> `specs/requirements.yaml`. Two runs are recorded. **Before** remediation, 53 CRITICAL findings
> were in 8 of 9 product images. **After** remediation (trixie bases pinned by digest, Debian
> security upgrade layer), **6 CRITICAL findings remain**: 3 CVEs without a fixed Debian package,
> each in `worker` and `media-tools`. Result of both runs: **fail**. The gate stays failing until
> a maintainer decides on these three CVEs. NFR-26 is **not** shown to pass.

| Field | Value |
|---|---|
| Requirement | NFR-26 (release CVE scan, no unmitigated critical vulnerability in shipped dependencies; signatures and SBOM) |
| Closes scope gap | "OS packages in container base images" of [nfr-26-cve-scan-2026-12-21.md](nfr-26-cve-scan-2026-12-21.md) |
| Run at | before: 2026-12-21, about 11:20Z–11:24Z; after: about 11:36Z–11:38Z (same Trivy database, updated 2026-12-21T07:15:08Z) |
| Executed by | automated agent (NFR-26 image-scan task); not a maintainer review |
| Tree | branch `feat/nfr-26-image-scan-sbom` off `main` `2779338`. Before: commit `ce35bd5` (Dockerfiles as on `main`). After: the base-image remediation commit of this branch |
| Host | Windows 11 Pro 10.0.26300, Docker Desktop (engine 29.7.2, WSL 2) |
| Scanner | Trivy 0.77.0, `aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36`, vulnerability DB schema 2 |
| Build command | before: `uv run python scripts/dev/build_images.py --tag dev`; after: `… --tag nfr26`. Exit 0 both times, all 9 images built |
| Scan command | `uv run python scripts/dev/image_scan.py --tag <tag> --third-party` |
| Exit status | `1` both times (gate: CRITICAL findings in product images) |
| Raw output | [before](data/image-scan-2026-12-21/image-scan-summary-before.json) and [after](data/image-scan-2026-12-21/image-scan-summary-after.json) summaries: counts per image, every CRITICAL and HIGH finding with package, installed and fixed version |

On the reference host, Application Control blocks the worktree's own `.venv` interpreter, so both
scripts ran with the main checkout's virtual environment interpreter. That interpreter runs the
same code from this worktree. The per-image Trivy JSON and SARIF reports (57 MB in total) are not
committed. The command above recreates them in `build/image-scan/`, and the `image-scan` workflow
uploads them as an artifact.

## After remediation

Changes (commit "fix(images): …" on this branch):

* Every Debian-based product image moved to Debian 13.8 (trixie). Bases are pinned by tag **and**
  digest: `python:3.12.16-slim-trixie@sha256:d3483490…` (api, mcp, worker, runner, fault-proxy;
  Python 3.12 kept), `node:24.24.0-trixie-slim@sha256:fc3d17e5…` (web; Node 24 kept),
  `debian:13.8-slim@sha256:faa19aad…` (engine, media-tools).
* Every Debian runtime stage runs `apt-get -y upgrade --no-install-recommends` and removes the
  apt lists and archives in the same layer.
* `browser-runner` is unchanged. It has no CRITICAL finding, and its Playwright base tag must
  match `playwright-core`.
* Removed packages: none. `perl-base` is an essential Debian package, and the upgrade fixes it.
  `libsqlite3-0` is needed by Python's `sqlite3` module (SQLite backend of the API). On trixie it
  no longer has a CRITICAL finding. `libmbedcrypto16` and `libxml2` are hard dependencies of
  FFmpeg's `libavformat61` (see below).
* Distroless or slimmer bases were not tried. The images need `git`, FFmpeg and Tesseract, or a
  shell-free CLI contract, so this would be a larger change.

| Image | OS before → after | CRITICAL before → after | HIGH before → after | MEDIUM | LOW | UNKNOWN |
|---|---|---:|---:|---:|---:|---:|
| api | debian 12.13 → debian 13.8 | 6 → **0** | 140 → 71 | 175 | 139 | 20 |
| browser-runner | ubuntu 24.04 → ubuntu 24.04 | 0 → **0** | 24 → 24 | 925 | 51 | 0 |
| engine | debian 13.2 → debian 13.8 | 5 → **0** | 119 → 50 | 71 | 66 | 20 |
| fault-proxy | debian 12.13 → debian 13.8 | 9 → **0** | 129 → 51 | 77 | 69 | 20 |
| mcp | debian 12.13 → debian 13.8 | 9 → **0** | 129 → 51 | 77 | 69 | 20 |
| media-tools | debian 13.2 → debian 13.8 | 8 → **3** | 162 → 93 | 492 | 275 | 257 |
| runner | debian 12.13 → debian 13.8 | 9 → **0** | 129 → 51 | 82 | 70 | 20 |
| web | debian 12.15 → debian 13.8 | 1 → **0** | 31 → 72 | 77 | 66 | 20 |
| worker | debian 13.3 → debian 13.8 | 6 → **3** | 194 → 124 | 555 | 322 | 259 |
| **Total** | | 53 → **6** | 1057 → 587 | 2531 | 1127 | 636 |

Image IDs scanned after remediation: `bugclone/api:nfr26` `c089e6fabc05`, `bugclone/browser-runner:nfr26` `21db298f04f2`, `bugclone/engine:nfr26` `acbf56c6a40c`, `bugclone/fault-proxy:nfr26` `1028cff0e2f7`, `bugclone/mcp:nfr26` `973c6a3de3ed`, `bugclone/media-tools:nfr26` `beeba3e76ef7`, `bugclone/runner:nfr26` `3ac146302ba9`, `bugclone/web:nfr26` `2b94da0a2ea8`, `bugclone/worker:nfr26` `4dafcc09b98d`.

`web` HIGH went up from 31 to 72. The trixie package set has more HIGH entries without a fix
(`will_not_fix` or `affected`) than the bookworm one had, and no CRITICAL. The HIGH findings
are listed in the after summary for triage.

### Remaining CRITICAL findings (no fixed package in Debian 13)

| CVE | Package and installed version | Status | Images | Reachability |
|---|---|---|---|---|
| CVE-2026-115490 | libmbedcrypto16 3.6.6-0.1~deb13u1 | affected, no fix | worker, media-tools | Only through `librist4` (rist:// protocol). `bugclone_media` runs FFmpeg with `-protocol_whitelist file` and an explicit `file:` input, and media-tools containers run with `--network none` |
| CVE-2026-116375 | libmbedcrypto16 3.6.6-0.1~deb13u1 | affected, no fix | worker, media-tools | Same as above |
| CVE-2026-6653 | libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u3 | affected, no fix | worker, media-tools | Hard dependency of `libavformat61`. FFmpeg parses XML for DASH or IMF manifests. On 2026-12-21 the demuxer was not restricted; since 2026-12-22 it is (see the follow-up below) |

On 2026-12-21 and 2026-12-22 these were **not** suppressed and the gate failed. Since 2026-12-23 they
are accepted for a limited time on the repository owner's instruction (see
[Follow-up 2026-12-23](#follow-up-2026-12-23-time-limited-acceptance)).

### Image tests after remediation

The images were rebuilt from this branch and tagged `:dev` for the tests:

| Suite | Result |
|---|---|
| `tests/contract` Docker-marked (compose render, `docker build --check`, helm, promtool, caddy, otelcol) together with the media container, engine-bridge client and fault-proxy Docker tests | 27 passed |
| `workers/runner-launcher`, `packages/engine-bridge`, `workers/media-worker` (`-m "docker or integration"`) | 29 passed, 3 skipped (no Kubernetes cluster; host ffmpeg and tesseract not installed: host-only tests, unrelated to the images) |
| `workers/runner-launcher/tests/test_runner_units.py` | 17 passed |
| `workers/orchestrator/tests/test_e2e_docker.py` and `tests/e2e/test_stack_e2e.py` (one full compose stack: api, worker, web, mcp) | 5 passed, 1 xfailed (the test's own expected negative control, `WAREHOUSE_NEGATIVE_CONTROL_XFAIL`) |

The tests ran with the main checkout's interpreter (see above), which imports the package sources
of the main checkout. This branch changes no Python package code, only Dockerfiles and tests.

## Follow-up 2026-12-22: FFmpeg input policy and rescan

> Automated agent record, pending maintainer acceptance. It changes no ignore file and accepts no risk.

**Product mitigation** (`workers/media-worker/src/bugclone_media/video.py`). This is the only place in the
repository that runs `ffmpeg` or `ffprobe` on product data. A repository-wide search found no other
invocation outside tests.

* `ffmpeg_input_format()` checks the bytes before FFmpeg is looked up. Only MP4/QuickTime (`mov`),
  Matroska/WebM (`matroska`) and AVI (`avi`) pass. Other inputs get a typed `MediaRejectedError`:
  * DASH MPD, IMF CPL, HLS playlists and any other content: `unsupported_video_format` (HTTP class 415);
  * URL or protocol inputs (`rist://`, `concat:`, `file:`): `url_input_not_allowed`;
  * anything that is not a regular local file: `unreadable`.
* Every `ffmpeg`/`ffprobe` call passes these input options before the single `file:` input:
  * `-protocol_whitelist file`;
  * `-format_whitelist mov,matroska,avi`;
  * `-f <demuxer>`.
  So FFmpeg itself refuses the DASH and IMF demuxers (libxml2) and the rist protocol (librist, libmbedcrypto16).
* Tests:
  * `workers/media-worker/tests/test_ffmpeg_input_policy.py`: 16 tests with a stand-in binary that records every call. DASH, IMF and HLS inputs, including ones disguised as `.mp4`/`.mov`/`.webm` or with a BOM, are rejected with no FFmpeg call. So are `rist://` and `concat:` inputs and uploaded manifests. Synthetic MP4, QuickTime, WebM and AVI still run, and the tests check the exact options.
  * `test_media_container_docker.py::test_shipped_ffmpeg_refuses_xml_demuxers_and_rist_under_the_input_policy`: the real FFmpeg 7.1.6 of the image, with the same options, answers "not on whitelist" for `-f dash` and `-f imf`, and "Protocol 'rist' not on whitelist" for `rist://`. It passed on `bugclone/media-tools:cve1222` and `bugclone/worker:cve1222`.

**Debian packages, checked 2026-12-22** (`apt-cache policy` in `debian:13.8-slim` with trixie,
trixie-security and trixie-backports):

* `libmbedcrypto16`: 3.6.6-0.1~deb13u1 is the only version, so there is no fix.
* `libxml2`: 2.12.7+dfsg+really2.9.14-2.1+deb13u3 is the newest version, so there is no fix. The backports package `libxml2-16` 2.15.4 has a different soname that `libavformat61` does not link.
* `libavformat61` 7:7.1.6-0+deb13u1 (trixie-security) depends on `librist4` and `libxml2`. No Debian variant without librist exists. Dropping `librist4`/`libmbedcrypto16` would need a self-built or third-party FFmpeg, so no Dockerfile change was made.
* The other installed users of libxml2 in both images are `librsvg2-2`, `libbluray2`, `libarchive13t64`, `shared-mime-info` and `libllvm19` (`apt-cache rdepends --installed`). The product does not call them on uploads. `libbluray2` needs the `bluray` protocol, which the whitelist refuses. This record does not show whether FFmpeg's librsvg SVG decoder could be selected for a stream inside an allowed container.

**Rescan, 2026-12-22.** `build_images.py --only worker --only media-tools --tag cve1222`, then
`image_scan.py --only worker --only media-tools --tag cve1222`, with the same pinned Trivy 0.77.0 and DB updated
2026-12-22T07:12:42Z. Exit status: fail. Summary:
[image-scan-summary-2026-12-22.json](data/image-scan-2026-12-21/image-scan-summary-2026-12-22.json).

| Image | Image ID | CRITICAL | HIGH |
|---|---|---:|---:|
| media-tools | `f9bbc919ec01` | 3 | 99 |
| worker | `aad339f8fe48` | 3 | 127 |

The CRITICAL findings are the same three CVEs (CVE-2026-115490, CVE-2026-116375, CVE-2026-6653), still
`affected` with no fixed version. They were not suppressed in this rescan, and the gate failed.

## Follow-up 2026-12-23: time-limited acceptance

> Automated agent record. The acceptance below follows the repository owner's chat instruction of
> 2026-12-23. It is not a maintainer risk approval recorded through change control (§20.7), and it
> does not edit `specs/requirements.yaml`.

**Debian rechecked 2026-12-23** ([security-tracker.debian.org](https://security-tracker.debian.org/tracker/CVE-2026-6653)).
For trixie, `mbedtls` 3.6.6-0.1~deb13u1 (CVE-2026-115490, CVE-2026-116375) and `libxml2`
2.12.7+dfsg+really2.9.14-2.1+deb13u3 (CVE-2026-6653) are listed as "vulnerable" and marked
`<no-dsa>` (minor issue). There is no fixed build in trixie, trixie-security or trixie-backports.
Only unstable has a fixed libxml2.

**What changed.** `security/trivyignore.proposed.yaml` became `security/trivyignore.yaml`.
`scripts/dev/image_scan.py` now passes it to Trivy (`--ignorefile`, mounted read-only) for
**product** image scans only. The rules:

* Every entry names an exact package version (purl), a statement with the reason and the mitigation
  (the FFmpeg input policy of PR #45), and `expired_at: 2027-01-22`.
* The script refuses an entry without these, or one that expires more than 45 days ahead.
* Trivy stops applying an entry after its expiry or when the package version changes. The CRITICAL
  finding then fails the gate again.
* Any other CRITICAL finding in a product image still fails the gate.
* The summary lists the accepted entries (`accepted`). Expired ones are warnings.
* `--no-ignorefile` shows the full findings.

Contract tests are in `tests/contract/test_image_scan.py`.

**CI result, 2026-12-23.** The `image-scan` run of this branch (pinned Trivy 0.77.0):
[actions run 51214232800](https://github.com/ElmarNazarov/BugClone/actions/runs/51214232800).

* Result: **pass**, with 0 CRITICAL findings in all 10 product images.
* `worker` and `media-tools` show 0 CRITICAL with the three entries listed as `ACCEPTED` until
  2027-01-22.
* Third-party images stay report-only: `postgres:16.16-alpine` has 1 CRITICAL and
  `temporalio/auto-setup:1.29.7` has 9, all with fixed upstream versions. These are warnings and do
  not fail the gate.

## Before remediation: how the scan ran

* Each product image (`bugclone/<name>:dev`) was exported with `docker save`. Trivy read the
  archive in a throwaway `bctest-trivy-*` container with `--network none`, `--skip-db-update` and
  `--offline-scan`. The Docker socket was not mounted into the scanner.
* The vulnerability database was downloaded once into `build/trivy-cache/` (git-ignored).
* The third-party images pinned in `infrastructure/compose/` were scanned from their registry
  (`--image-src remote`). Their findings are reported only and do not fail the gate.
* Scanners: `vuln` only (OS packages and language packages found in the image). Secret and
  misconfiguration scanning were not part of this run.
* All `bctest-` containers were removed (`--rm` plus `docker rm --force` after each run).

## Before remediation: product images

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

What the findings showed (all addressed by the remediation above, except the three CVEs still
open):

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

## Third-party images (report-only, same in both runs)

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

* **Signatures and SBOM.** They are not part of this branch any more. The GA release pipeline on
  `main` (#59) builds SBOMs and checksums and signs keylessly
  ([pipeline record](ga-release-pipeline-2026-12-23.md)). No signed release exists yet.
* **Compose and Helm runtime images** that are not in compose, such as the Helm chart's optional
  evaluation PostgreSQL, unless they use the same pinned reference.
* `examples/` demo images (fictional, never shipped).

## Decisions for the maintainer

1. Accept or reject this record as NFR-26 evidence for the image-scan part. Record the entry in
   `specs/requirements.yaml` with `scripts/spec/record_evidence.py`; this agent did not edit
   that file.
2. Review the time-limited acceptance of the three CRITICAL CVEs without a fix (worker,
   media-tools) in `security/trivyignore.yaml`. It expires on 2027-01-22. It was made on the
   repository owner's instruction of 2026-12-23 and is not a risk approval recorded through change
   control (§20.7).
3. Decide whether CRITICAL findings in third-party compose images (`postgres:16.16-alpine`,
   `temporalio/auto-setup:1.29.7`) should also fail the gate, and whether to bump those pins.
   Currently they are report-only.
