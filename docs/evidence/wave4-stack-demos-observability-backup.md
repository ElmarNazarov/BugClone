# Wave 4 stack evidence: four demo apps, the observability overlay and a Compose backup drill

**Who and where.** An automated agent (the Claude Code wave-4 "stack builder", branch
`wave4/stack`, git worktree) ran everything below on the maintainer's workstation:

* Windows 11 Pro 10.0.26300, AMD64, 20 logical CPUs, 64 GiB RAM;
* Docker Desktop, server 29.7.2, Compose 5.4.0; the Docker VM has 20 CPUs and 15.62 GiB;
* Python 3.12.9, uv 0.11.32, just 1.59.0.

Other agents ran their own Docker workloads on the same daemon at the same time, so the timings
include that contention. This file restates commands that were run and their output; no number was
filled in by hand. It is an automated agent's record, not a maintainer review or approval. All data
is synthetic (the fictional demo apps in `examples/`).

Images: `bugclone/*:dev` built with `just build-images` from 09:26:51 to 09:28:36 UTC (1 min 44.8 s):
`api` `sha256:8f60d11b2106` (140.0 MB), `worker` `sha256:9eef22a1a6f1` (404.6 MB), `web`
`sha256:878942fee4a5` (93.4 MB), `mcp` `sha256:2457a8929801` (60.1 MB), `runner`
`sha256:bb88f0156e63` (60.3 MB), `engine` `sha256:e5ea1188efce` (31.7 MB).

## 1. Demo apps on the whole stack (FR-48, T-30)

Command: `uv run python scripts/dev/stack_evidence.py` (`just evidence`), which runs
`tests/e2e/test_stack_e2e.py` once: one throw-away compose project with ephemeral loopback ports,
the front-door test, then one test per demo app, each from the synthetic report to
`VERIFIED_REPRODUCTION`, a signed capsule, an offline replay and `VERIFIED_ON_PATCH`. Operator
approvals were given non-interactively by the test (`--yes` semantics), each bound to the printed
scope hash.

| Run | Window (UTC) | Git revision | Project | Result |
|---|---|---|---|---|
| A | 10:02:26 – 10:23:41 | `d0c12ae` plus uncommitted test changes (committed as `ebca25e`) | `bctest-stack-d4731194ab` | 3 passed, 1 failed, 1 xfailed (1270.6 s) |
| B | 10:24:12 – 10:28:06 | `c2fc3ba` (the 409 retry) plus the same test changes; `--case demo-order-system` | `bctest-stack-55b0a23d89` | 2 passed (229.2 s) |

Run A: `docker compose up -d --wait` plus token 40.8 s, teardown 4.3 s. Run B: 26.6 s and 9.9 s.
Both runs: front doors (API `/readyz`, web `/login`, MCP `initialize` with and without a token) ok;
no container, network, volume or sandbox of the project left afterwards.

| Demo app (profile) | Run | Result | Replays, negative control | Minimal dataset | Capsule | Offline replay | Fix | Total |
|---|---|---|---|---|---|---|---|---|
| `demo-order-system` (UI + API + PostgreSQL) | B | **VERIFIED_REPRODUCTION** | 3/3, PASS | 5 of 1054 rows (`one_minimal`) | 30,779 bytes, signature verified | VERIFIED_REPRODUCTION, matches capsule, PASS | **VERIFIED_ON_PATCH** on `91ca1049345c` | 188.7 s |
| `demo-api` (API only, Node.js) | A | **VERIFIED_REPRODUCTION** | 3/3, PASS | 3 of 1081 rows (`one_minimal`) | 33,724 bytes, signature verified | VERIFIED_REPRODUCTION, matches capsule, PASS | **VERIFIED_ON_PATCH** on `845997ad64ea` | 522.5 s |
| `demo-data-only` (PostgreSQL + report tool) | A | **VERIFIED_REPRODUCTION** | 3/3, PASS | 42 of 1013 rows (`budget_exhausted`) | 34,888 bytes, signature verified | VERIFIED_REPRODUCTION, matches capsule, PASS | **VERIFIED_ON_PATCH** on `ebf62440722b` | 483.9 s |
| `warehouse-crm` (API with synthetic roles) | A | `CANDIDATE` (xfail) | negative control `MATCHED_FAILURE` | | | | | 204.7 s |
| `demo-order-system` | A | error at `reproduce` | | | | | | 8.7 s |

Step timings (s):

* `demo-order-system` (B): analysis plan `PLAN_READY`; reproduce 54.8, export capsule 2.25, verify
  capsule 1.84, offline replay 34.91, verify fix 88.33.
* `demo-api` (A): approved oracle plan; reproduce 341.48, export capsule 10.84, verify capsule
  1.84, offline replay 58.48, verify fix 100.5.
* `demo-data-only` (A): approved oracle plan; reproduce 375.62, export capsule 2.14, verify capsule
  1.12, offline replay 40.94, verify fix 57.64.

Approvals decided in every passing case: `LAUNCH_PLAN`, `ENABLE_DEPENDENCY_EGRESS` (image build),
`EXPORT_CAPSULE`, `ENABLE_DEPENDENCY_EGRESS` (fix run).

**`demo-order-system` in run A** failed before any sandbox started: `POST
/api/v1/cases/{id}/runs` answered `409 VERSION_CONFLICT` ("resource was modified concurrently;
reload and retry") right after the plan approval. The API rolled the request back. `run_demo.py` now
retries such a start with the same idempotency key (commit `c2fc3ba`); run B is the rerun of that
case with the fix and passed.

**`warehouse-crm`** ended `CANDIDATE`: the reproduction matched, but the dataset negative control
(the minimal fixture without the triggering rows) still reproduced the over-allocation
(`MATCHED_FAILURE`), so the deterministic gate did not grant `VERIFIED_REPRODUCTION`. The trigger
`sum(allocations.quantity) > order_quantity` cannot express the stored `orders.allocated_quantity`
that the API's confirm check reads. The test reports `xfail` for exactly this reason; the requests
to the orchestrator and the predicate language are in `tests/e2e/README.md`. Three demo apps
(UI + API + PostgreSQL, API only, data only, the Master §17 profiles) verified end to end.

Two example changes made the passing runs possible and are recorded in `examples/README.md`:
`demo-data-only`'s oracle precondition no longer restates the trigger (before: negative control
`INCONCLUSIVE`, run `CANDIDATE`), and `demo-api`'s offline image build now fails in about 6 s with
`npm ping` instead of about 402 s for `npm ci` (both measured with `docker build --network none
--no-cache`; the `npm ci` figure even with lowered npm retry settings). With network the build took
about 4 s.

## 2. Observability overlay live (FR-44, FP-27)

Command: `BUGCLONE_E2E_RECORD_DIR=... uv run python -m pytest -p no:cacheprovider
tests/e2e/test_observability_e2e.py -v -rs`, 10:04:13 – 10:05:21 UTC, at `d0c12ae` plus the
uncommitted overlay and test changes committed right after as `5e35515` – `29e7e45`; project
`bctest-obs-7b267737cc`. Result: **3 passed, 1 skipped** in 65.98 s.

| Check | Result |
|---|---|
| `docker compose up --wait` (local stack + collector, Prometheus, Grafana) | 38.84 s |
| Prometheus targets | `bugclone`, `bugclone-worker`, `otel-collector`, `prometheus` up; `promtool check config` ok inside the container |
| Alert rules loaded | 9 |
| Grafana | `/api/health` database ok; anonymous `/api/search` 401; datasource `bugclone-prometheus` health OK; dashboards `bugclone-overview` and `bugclone-operations` provisioned |
| OTLP | a probe gauge sent over OTLP/HTTP arrived in Prometheus (1 series) without `user.email`, the API key attribute or the authorization header; `otelcol_receiver_accepted_spans` = 1 for the probe span |
| API scrape (job `bugclone-api`) | **skipped**: target wired and down with "server returned HTTP status 401 Unauthorized"; `GET /metrics` answered 401 with and without the scrape token, because the API image does not implement `BUGCLONE_METRICS_TOKEN` yet (wave4/api, INTERFACES 8) |
| Teardown | 5.27 s; no container, network or volume left |

An earlier attempt at 10:02 failed the Grafana check with status 0 (Grafana still migrating its
database when `up --wait` returned); Grafana now has a healthcheck and the test waits for
`/api/health`.

## 3. Backup and restore drill, local Compose stack (NFR-19, FT-22)

Procedure: `docs/operations/backup-restore.md`, "Local Compose stack". Exploratory throw-away stack
`bctest-stack-ex3946a97a` (ephemeral ports) holding 4 projects with demo runs and two exported,
signed capsules (`01a292d9-aa44-7386-b2cf-ed4297d91534`, 34,894 bytes, and
`01a292d8-24ea-723d-bd8b-fae083368fb9`, 33,704 bytes). Times are wall-clock times of each command.

| Step (UTC) | Command | Time | Size |
|---|---|---|---|
| backup 09:59:34 | `docker compose exec -T metadata-db pg_dump -U bugclone -Fc bugclone > bugclone-db.dump` | 0.651 s | 535,806 bytes |
| | `docker run --rm -v <project>_bugclone-home:/data:ro -v <dir>:/backup postgres:16.16-alpine tar -C /data --exclude=./token --exclude=./tmp --exclude=./locks --exclude=./sandboxes -cf /backup/bugclone-home.tar .` | 1.248 s | 4,555,264 bytes |
| | `stack.py down --volumes` | | |
| restore 09:59:49 | `docker compose up --detach --wait metadata-db` and `docker compose create` | 8.418 s | |
| | `pg_restore -U bugclone -d bugclone --no-owner --exit-on-error < bugclone-db.dump` | 2.206 s | |
| | untar into the new home volume | 1.399 s | |
| | `stack.py up` (migrate, all services healthy; the old CLI token was still accepted) | 20.836 s | |
| | **restore start to a ready stack** | **≈ 32.9 s** | |

The home archive held `cas/` (131 members), `keys/` (3), `signing.key`, `snapshots/` (162),
`worker-receipts/` (13), `demo-repos/` and `logs/`; the token file and transient directories were
excluded.

Verification after the restore: 4 of 4 projects present; the capsule signing public key
byte-identical to the one read before the backup; both capsule artifacts `PUBLISHED` with SHA-256
equal to the archives downloaded before the backup, and exactly one CAS object for each in the
restored volume; a fresh export after the restore (capsule `e80295d961f5`) passed `bugclone capsule
verify --require-signature` against the pre-backup key (exit 0). Re-downloading a capsule whose
export approval had been consumed before the backup was refused with 403 `APPROVAL_REQUIRED`, which
is the single-use approval rule, not a restore defect. Total elapsed time including the manual
verification and two failed verification attempts: 114.3 s. The stack was torn down afterwards with
no container, volume, network or sandbox left.

The process-level drill of `python -m bugclone_api backup/restore` (lite home) is recorded in
[api-governance-backup-restore-drill.md](api-governance-backup-restore-drill.md).
