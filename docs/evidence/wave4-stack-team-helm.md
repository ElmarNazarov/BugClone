# Wave 4 stack evidence: the team overlay live and the Helm chart offline

**Who and where.** An automated agent (the Claude Code wave-4 "stack builder", branch
`wave4/stack`, git worktree) ran these checks on the maintainer's workstation:
Windows 11 Pro 10.0.26300 (AMD64, 20 logical CPUs), Docker Desktop server 29.7.2 with Compose
5.4.0, Python 3.12.9. Other agents used the same Docker daemon at the same time. This file restates
what was run and its output; it is not a maintainer review or approval. All identities, secrets and
data are synthetic and were generated per run.

## 1. Team overlay (FP-25, FP-26, FR-47)

Command: `BUGCLONE_E2E_RECORD_DIR=... uv run python -m pytest -p no:cacheprovider
tests/e2e/test_team_e2e.py -v -rsx`, 10:32:13 – 10:35:08 UTC, at commit `ebca25e` plus the test file
committed as `4260f6d`. Project `bctest-team-2b9eb35769`.

Stack: `compose.local.yaml` + `compose.team.yaml` + a test-only override written to the temporary
home (Caddy on `127.0.0.1::443`, Temporal UI on `127.0.0.1::8080`, API on `127.0.0.1::7460` for the
test client, and `ghcr.io/dexidp/dex:v2.46.0@sha256:933fcd3f…` with one static user
`operator@bugclone.test`), env file with `BUGCLONE_DOMAIN=bugclone.test`, `BUGCLONE_TLS=internal`,
random database passwords and `BUGCLONE_OIDC_ISSUER=http://dex:5556/dex`. Images:
`temporalio/auto-setup:1.29.7`, `temporalio/ui:2.61.0`, `caddy:2.10.2`, `postgres:16.16-alpine` and
the `bugclone/*:dev` images listed in
[wave4-stack-demos-observability-backup.md](wave4-stack-demos-observability-backup.md).

Result: **4 passed, 1 xfailed** in 173.46 s (the run includes the two Helm tests of section 2).

| Check | Result |
|---|---|
| `docker compose up --wait` of every service except the worker (metadata-db, migrate, api, web, mcp, temporal-db, temporal, temporal-ui, caddy, dex) | 25.5 s |
| Caddy TLS | certificate for `bugclone.test` verified against Caddy's local root CA (read from the `caddy-data` volume); TLS 1.3; the public trust store refuses it (`SSLCertVerificationError`) |
| Caddy headers and routes | `/healthz` 200 with HSTS `max-age=31536000`, `nosniff`, `X-Frame-Options: DENY`, no `Server` header; `/readyz`, `/metrics`, `/api/v1/readyz` 404; `/api/v1/me` without a token 401 |
| OIDC (password grant at Dex, bearer through Caddy) | `/api/v1/me` 200 as `oidc:<sub>`, kind `user`, display name `operator`, no operator role; a tampered signature 401; a wrong password at Dex 401 |
| Temporal | namespace `bugclone` described by `temporal operator namespace describe`; Temporal UI 200 |
| Temporal worker | **not healthy within 120 s → xfail** (see below) |
| Teardown | 6.7 s; no container, network or volume of the project and no sandbox left |

**Temporal worker defect (xfail).** `python -m bugclone_orchestrator temporal-worker` exits at start
with `AttributeError: 'method' object has no attribute '__temporal_activity_definition'`:
`run_temporal_worker` applies `activity.defn(name=...)` to the bound method `RunActivities.drive`,
which temporalio 1.38 refuses. No run can be driven by Temporal until the orchestrator registers a
decorated function or a method decorated in its class; the demo through Temporal therefore did not
run. The test reports `xfail` only for this exact error and fails for any other worker problem. The
request is listed in `tests/e2e/README.md` ("Cross-package requests").

Found and fixed on the way (commit `c3dbdba`): the team overlay did not set
`BUGCLONE_TEMPORAL_NAMESPACE`, so the worker would have polled the namespace `default`, while
`temporalio/auto-setup` creates only `bugclone` (`DEFAULT_NAMESPACE`). Earlier attempts of the same
test (10:24 and 10:26 UTC) failed on test-harness problems that were fixed before the recorded run:
Dex needs a writable `/tmp` under `read_only: true`, and the TLS peer facts must be read before the
connection closes.

## 2. Helm chart offline (FP-26, FT-27)

No cluster. `alpine/helm:3.22.2` renders `infrastructure/helm/bugclone` with team values
(`config.workflowBackend=temporal`, `config.temporalAddress=temporal-frontend.temporal.svc:7233`,
OIDC issuer, audience and JWKS URL, `postgresql.enabled=true`, ingress for `bugclone.test` with TLS
secret, remote Docker runner over TLS), and
`ghcr.io/yannh/kubeconform:v0.8.0@sha256:faffaf43…` validates the output with `-strict` against the
Kubernetes JSON schemas (downloaded by kubeconform from the kubernetes-json-schema project).

| `--kube-version` / `-kubernetes-version` | Rendered documents | valid | invalid | errors | skipped | Time |
|---|---|---|---|---|---|---|
| 1.27.0 (the chart's minimum) | 27 | 27 | 0 | 0 | 0 | 3.1 s |
| 1.33.0 | 27 | 27 | 0 | 0 | 0 | 2.9 s |

The same check runs as `tests/e2e/test_team_e2e.py::test_helm_chart_renders_valid_manifests_offline`
(passed for both versions in the run of section 1). `helm lint`, the restricted Pod Security checks
and the refusal of insecure values stay in `tests/contract/test_infrastructure.py`.
