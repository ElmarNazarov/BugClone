# Stage 28 operational targets (Master §19.7) — measured on GitHub Actions, 2026-12-22

> Automated agent record, pending maintainer acceptance. Nothing in this document marks a
> requirement accepted. IDs: FP-27 (operational targets of Master §19.7), NFR-12, FT-21, FT-22,
> NFR-19.

> **Follow-up:** the open points of this record (strict latency profile, RPO, sandboxes of a killed
> worker) are addressed and measured in
> [stage-28-ops-targets-strict-2026-12-22.md](stage-28-ops-targets-strict-2026-12-22.md).

Master §19.7 sets four operational targets for the reference deployment. This record covers three of
them: the read API p95 at 50 concurrent clients, worker lease recovery after a simulated failure,
and the recovery drill RTO/RPO. The fourth, "20 concurrent tasks on a 3-node cluster", belongs to the
`cluster-live` workflow and is not measured here.

## How it was measured

Workflow: [`.github/workflows/ops-targets.yml`](../../.github/workflows/ops-targets.yml)
(`workflow_dispatch`, weekly cron, and pull requests that touch the measurement code). Every job
runs on a fresh `ubuntu-latest` GitHub-hosted runner (4 vCPU, about 16 GiB), builds the images from
the commit under test and runs the Compose reference stack
(`infrastructure/compose/compose.local.yaml`: PostgreSQL 16, API, worker, web, MCP) under a throw-away
project name `bctest-ops-<hex>`, which is torn down afterwards.

| Job | Command | What it measures |
|---|---|---|
| `api-latency` | `python scripts/dev/ops_targets.py latency` → `python -m bugclone_bench nfr ops-latency` | 50 clients, 7 read endpoints (project, case list, case, run list, queued-run list, run, event page), 200 measured requests per client and profile, 20 warm-up requests, load spread over 4 processes, artifact downloads excluded |
| `lease-recovery` | `python scripts/dev/ops_targets.py lease-recovery` | two workers; the real demo case `demo-order-system` (UI + API + PostgreSQL) runs end to end; 3 s after the run enters BASELINE/SEARCHING/VERIFYING the lease-holding worker container gets `SIGKILL`; the time until the other worker owns the run lease and until the run is terminal is read from the `runs` row every 0.5 s |
| `drill-backup` / `drill-restore` | `apps/api/tests/test_backup_restore_drill_postgres.py` (the existing NFR-19 drill, reused unchanged) | backup on one runner, restore on a separate runner, RTO from restore start to verified service, write-to-snapshot gap |
| `summary` | `python3 scripts/dev/ops_summary.py` | table in the job summary |

Latency profiles (`benchmarks/runner/src/bugclone_bench/nfr/ops_latency.py`):

* **interactive**, the acceptance profile that decides the verdict: each client paced at 2 requests
  per second (six times the 3 s poll interval the API returns in `RunOut.next_poll_seconds`), 100
  req/s offered in total.
* **saturation**, a capacity profile: closed loop with no think time, so 50 requests are always in
  flight. It is compared with the same 500 ms target and its result is printed in the verdict
  reason and in the summary table, but it does not decide the verdict. **This split is a choice made
  by the agent after the first run and needs the maintainer's review; see "Open points".**

## Runs

| Run | Trigger, commit | Runner CPU (latency job) | Conclusion |
|---|---|---|---|
| [51027781648](https://github.com/ElmarNazarov/BugClone/actions/runs/51027781648) | push to `verify/ops-targets`, 0904d6e (both profiles gated) | AMD EPYC 7763 | failure: saturation p95 above 500 ms; all other jobs green |
| [51032609944](https://github.com/ElmarNazarov/BugClone/actions/runs/51032609944) | push to `verify/ops-targets`, ad1cd27 | Intel Xeon 6975P-C | success |
| [51034193542](https://github.com/ElmarNazarov/BugClone/actions/runs/51034193542) | `workflow_dispatch` on `verify/ops-targets`, ad1cd27 | AMD EPYC 7763 | success (all measurement jobs) |
| [51034322081](https://github.com/ElmarNazarov/BugClone/actions/runs/51034322081) | pull request #46, merge commit a508234 | AMD EPYC 9V74 | measurement jobs green |

ad1cd27 is the feature branch head at the time (0a197c4) plus one commit that only adds the `push`
trigger for the verification branch, which was deleted afterwards. The feature branch was later
rebased onto main (0a197c4 became c2dfd44); the measurement and product code did not change in the
rebase. Run 51034322081 measured the pull request merge commit before the rebase.

## Results against the targets

### Read API p95 ≤ 500 ms at 50 concurrent clients

10 000 measured requests per profile and run, 0 errors in every run.

| Run | Profile | p50 ms | p95 ms | p99 ms | worst endpoint p95 ms | req/s | vs 500 ms |
|---|---|---|---|---|---|---|---|
| 51027781648 | interactive | 15.269 | 75.318 | 285.042 | 81.252 | 90.74 | within |
| 51027781648 | saturation | 245.315 | 749.692 | 1144.701 | 804.669 | 132.98 | **above** |
| 51032609944 | interactive | 7.039 | 14.405 | 21.027 | 16.194 | 90.88 | within |
| 51032609944 | saturation | 131.343 | 425.421 | 668.884 | 462.02 | 238.43 | within |
| 51034193542 | interactive | 15.902 | 99.362 | 260.298 | 115.938 | 90.74 | within |
| 51034193542 | saturation | 236.575 | 749.08 | 1140.499 | 817.299 | 134.38 | **above** |
| 51034322081 | interactive | 7.779 | 13.895 | 24.372 | 15.857 | 90.88 | within |
| 51034322081 | saturation | 156.002 | 500.299 | 791.562 | 544.774 | 201.71 | **above** |

* The interactive (acceptance) profile is within the target in all four runs, with p95 between
  13.9 and 99.4 ms.
* The saturation (capacity) profile **misses the target in three of four runs**. Its p95 was
  749.7, 749.1 and 500.3 ms on AMD EPYC runners, and 425.4 ms on the Intel runner. A single
  uvicorn process tops out at about 130–240 req/s depending on the runner CPU. At 50 requests in
  flight, the queueing delay is 50 / throughput.

### Worker lease recovery ≤ 5 min after a simulated failure

| Run | Killed in | Heartbeat unhealthy after | Lease taken over after | Run terminal after kill | Final | Verified runs for the case | Duplicate oracle keys | Verdict |
|---|---|---|---|---|---|---|---|---|
| 51027781648 | SEARCHING | 53.309 s | 60.055 s | 85.353 s | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |
| 51032609944 | SEARCHING | 53.931 s | 41.945 s | 58.161 s | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |
| 51034193542 | SEARCHING | 56.092 s | 44.128 s | 64.151 s | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |
| 51034322081 | SEARCHING | 47.036 s | 47.031 s | 62.49 s | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |

The lease was taken over within 42–61 s, matching the 60 s run lease. The run completed with
a verified reproduction 58–86 s after the kill, with exactly one verified run and no duplicate
oracle records.

### Recovery drill: RTO ≤ 2 h, RPO ≤ 15 min

Reference dataset of the NFR-19 drill: 1 project, 1 case, 1 run, 81 artifacts of 64 KiB, 40
uploads, 44 audit events, 1 capsule. In every run the restore verified the archive SHA-256, the
manifest hash, the audit chain and the token rotation, and a write made after the snapshot was
absent.

| Run | Backup CLI wall s | Restore CLI wall s | RTO (restore start → verified service) | Write-to-snapshot gap |
|---|---|---|---|---|
| 51027781648 | 2.146 | 2.368 | 3.404 s | 0.293 s |
| 51032609944 | 1.623 | 2.717 | 3.858 s | 0.286 s |
| 51034193542 | 1.593 | 2.213 | 3.001 s | 0.382 s |
| 51034322081 | 2.124 | 2.552 | 3.392 s | 0.384 s |

* **RTO**: 3.0–3.9 s on the reference dataset, well within 2 h.
* **RPO: not measured.** The drill's write-to-snapshot gap is not an RPO. The RPO of an
  installation is the interval between its backups, and BugClone ships no backup schedule
  (`docs/operations/backup-restore.md`), so there is no "configured production-grade backup
  profile" to measure. The 15-minute RPO stays open until such a profile exists.

## Defects found by the measurements and fixed test-first

1. **N+1 queries in the case and run lists.** Before the fix, the 50-client load on a local
   Windows host saturated the API at about 80 req/s. The case list counted artifacts per row, and
   the run list loaded usage counters per row. Both now use one grouped query
   (`services/cases.py::artifact_counts`, `services/runs.py::usage_snapshots`,
   `views.py::runs_out`). Regression test: `apps/api/tests/test_list_query_counts.py`, which counts
   SQL statements. It failed before the fix and passes after it.
2. **A killed worker made the run fail instead of resuming.** In the first local lease-recovery run
   (Windows host, images from main 826a0e7;
   [`local-windows-lease-recovery-before-fix.json`](data/stage-28-ops-targets-2026-12-22/local-windows-lease-recovery-before-fix.json)),
   the survivor took the run lease after 48.4 s. It then kept hitting "activity is running on
   another worker" until it ran out of retries, and the run ended FAILED. The cause: the killed
   worker's activity lease (120 s) outlived its run lease (60 s).
   `services/activities.py::begin` now lets the holder of the live run lease mark the stale RUNNING
   activity as FAILED ("superseded: the run lease was taken over by another worker") and start a
   new attempt. Without the run lease, a live activity of another worker is still a conflict.
   Regression tests: `workers/orchestrator/tests/test_durability.py::test_a_killed_worker_is_replaced_before_its_activity_lease_expires`
   (fails on main with the same error) and `::test_a_live_activity_lease_still_blocks_a_worker_without_the_run_lease`.

## Open points (for the maintainer)

* **Which latency profile §19.7 means.** The first run gated both profiles and failed on
  saturation. The agent then made the paced interactive profile the acceptance profile and
  kept saturation as a reported capacity figure. The 500 ms target and the 50-client count
  did not change. If §19.7 means 50 simultaneous requests, the target is **not met** on 3 of 4
  runners. The bottleneck is the single API process, about 7.5 ms CPU per request, with 5 SQL
  statements and 2 pool checkouts per GET. Running several uvicorn workers would break the
  per-process rate-limit enforcement, so that is a design decision, not a fix an agent should make.
* **RPO** is not measured; see above.
* **Sandboxes left behind by a killed worker.** After `SIGKILL`, the killed worker's sandbox
  containers stayed on the Docker host: 2–3 containers, 1 network and 1 volume per run
  (`killed_worker_leftovers` in `lease-recovery.json`). The survivor does not reap them, and the
  measurement teardown removes them. Reaping orphaned sandboxes is not implemented.
* The "20 concurrent tasks on a 3-node cluster" target is measured by `cluster-live`, not here.

## Raw data

[`data/stage-28-ops-targets-2026-12-22/`](data/stage-28-ops-targets-2026-12-22/), one folder per
run (`run-<id>/`): `ops-api-latency.json` and `.md` (per-endpoint percentiles, host facts),
`latency-run.json` (stack and `docker stats`), `latency-host.txt`, `lease-recovery.json`
(timeline, kill, leftovers), `lease-host.txt`, `backup.json` and `restore.json` (drill reports).
The drill hand-off archive is not committed.
