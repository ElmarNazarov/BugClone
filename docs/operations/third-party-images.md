# Third-party images

The Compose files and the Helm chart run some images that BugClone does not build. They are
unmodified upstream builds, pinned by tag **and** index digest, so a rebuilt upstream tag cannot
change what an installation runs and every re-pin is a reviewed change
(`tests/contract/test_image_contents.py` fails on a tag without a digest).

| Image | Pin (tag) | Index digest | Used by |
|---|---|---|---|
| PostgreSQL | `postgres:16.16-alpine` | `sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93` | `metadata-db` (local stack), `temporal-db` (team), `backup`/`restore` (backup profile), Helm `postgresql.image` (evaluation only) |
| Caddy | `caddy:2.11.9` | `sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7` | team TLS entry point, the only internet-facing one |
| Temporal server and admin-tools | `temporalio/server:1.31.7`, `temporalio/admin-tools:1.31.7` | see `compose.team.yaml` | team workflow backend and its setup jobs |
| Temporal UI | `temporalio/ui:2.61.0` | `sha256:182cf87609221e4629beb63e81642c04933b4527681f2ac0a669188e4cd2901a` | team overlay, loopback only |
| Grafana | `grafana/grafana:13.4.1` | `sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7` | observability overlay, loopback only |
| Prometheus | `prom/prometheus:v3.17.0` | `sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c` | observability overlay, loopback only |
| OpenTelemetry Collector (contrib) | `otel/opentelemetry-collector-contrib:0.167.0` | `sha256:f563e1c93442c64c14b6922c9ec92ef611b74af509987e17014e685d64f2b8d0` | observability overlay, internal network |

How they are kept current:

* Each image is pinned to the newest upstream patch release of its minor line before 1.0 and on every
  BugClone release; a minor version is raised only when its line has no supported patch any more.
* The `image-scan` workflow scans them with Trivy every week (Wednesday 04:41 UTC) and on every
  change to `infrastructure/compose/`. Third-party findings are reported, not gating; the triage and
  the time-limited risk approval for their HIGH findings are decision DEC-028, confirmed by the
  maintainer on 2026-12-25 (risk approval until 2027-03-24), with the evidence in
  `docs/evidence/nfr-26-review-2026-12-25.md`.
* Check a digest yourself with `docker buildx imagetools inspect <image>:<tag>`.

**If you replace an image** (a managed PostgreSQL, your own reverse proxy, a rebuilt or mirrored
Grafana or Collector, a Helm `postgresql.image` override), you take over its patching: scanning,
re-pinning and reacting to upstream security releases are then your responsibility, and BugClone's
scans and release notes no longer cover it. A registry mirror that keeps the same digests keeps the
coverage.
