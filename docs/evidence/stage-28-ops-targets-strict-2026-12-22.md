# Stage 28 operational targets (Master §19.7): strict latency profile, backup-profile RPO and orphan cleanup, 2026-12-22

> Automated agent record, pending maintainer acceptance. Nothing in this document marks a
> requirement accepted. IDs: FP-27 (operational targets of Master §19.7), NFR-19, FT-21, FT-22.

This record follows [the first stage 28 measurement](stage-28-ops-targets-2026-12-22.md), which left
three points open: the 50-concurrent-clients latency profile missed p95 ≤ 500 ms on three of four
runners, the RPO ≤ 15 min was not measured because no production-grade backup profile existed, and a
killed worker's sandboxes stayed on the Docker host. The 500 ms target, the 50 clients, the 5-minute
lease recovery, the 2 h RTO and the 15-minute RPO are unchanged. The "20 concurrent tasks on a 3-node
cluster" target belongs to the `cluster-live` workflow and is not measured here.

## What changed

1. **Two API worker processes with a shared rate limiter.** A single uvicorn process saturated at
   about 130–240 req/s, so 50 requests in flight queued for 50 / throughput. The Compose stack now
   runs `uvicorn --workers ${BUGCLONE_API_WORKERS:-2}`. The per-principal request buckets (20/s,
   burst 120) and the per-client authentication-failure buckets keep their rates and semantics, but
   with `BUGCLONE_RATE_LIMIT_BACKEND=database` they live in an `UNLOGGED` PostgreSQL table
   (`rate_limit_buckets`, migration 0005, keys stored as SHA-256 digests). Each request updates
   them with one atomic statement timed by the database clock, so all processes and replicas draw
   from one budget. Starting more than one worker with the in-process backend is refused.
   Tests: `apps/api/tests/test_rate_limit_backends.py` (two apps on one PostgreSQL share the
   request budget and the authentication-failure budget; digests stored; database-clock refill;
   unlogged table) and the unchanged rate-limit tests in `test_auth.py`.
2. **The strict profile decides the verdict.** `bugclone_bench nfr ops-latency` now uses the closed
   loop with 50 requests always in flight (`saturation`) as the acceptance profile. The paced
   profile (2 req/s per client) is reported beside it as information. This reverses the split the
   first record asked the maintainer to review.
3. **Production-grade backup profile.** `infrastructure/compose/compose.backup.yaml` adds a `backup`
   service. It writes a `pg_dump -Fc` snapshot and a tar of the home volume at start and then every
   `BUGCLONE_BACKUP_INTERVAL_SECONDS` (default 300 s), writes each backup atomically with a
   `SHA256SUMS` manifest, keeps 288 backups, and reports unhealthy when backups stop. A one-off
   `restore` service restores the newest backup into an empty database and home. Documentation:
   [operations/backup-restore.md](../operations/backup-restore.md#production-grade-backup-profile).
4. **Lost-worker sandbox cleanup.** A worker that takes over a run removes the previous executor's
   sandboxes once that executor's heartbeat is older than three heartbeat intervals. The reaper
   removes the remaining recorded sandboxes of lost executors whose run lease has expired.
   Sandboxes of a live executor are never touched. Tests:
   `workers/orchestrator/tests/test_durability.py::test_the_survivor_removes_the_sandboxes_of_a_lost_worker_when_it_takes_over_the_run`
   and `::test_the_reaper_adopts_sandboxes_of_a_worker_only_after_its_heartbeat_lease_expired`.

## How it was measured

Workflow [`.github/workflows/ops-targets.yml`](../../.github/workflows/ops-targets.yml). Each job runs on a
fresh `ubuntu-latest` GitHub-hosted runner (4 vCPU, about 16 GiB), half of the Master reference host
(8 vCPU, 32 GiB). Each job builds the images from the commit under test and runs the Compose stack
under a throw-away project `bctest-ops-<hex>`, which is torn down afterwards.

* `api-latency`: unchanged method: 50 clients, 7 read endpoints, 20 warm-up and 200 measured requests
  per client and profile, load spread over 4 processes. The verdict now comes from the strict profile.
* `lease-recovery`: unchanged kill (SIGKILL of the lease-holding worker 3 s into BASELINE, SEARCHING or
  VERIFYING). The job now also fails unless every container, network and volume labelled with the
  killed worker's id is gone within `--reap-timeout` (420 s) of the kill. It records when they
  disappeared.
* `backup-drill` (new, `scripts/dev/ops_targets.py backup-drill`):
  1. Bring the stack up with `compose.backup.yaml` (interval 300 s).
  2. Create a synthetic case through the API every 2 s and record each acknowledgement time.
  3. Wait for two scheduled backups. Then, 20 s before the next one is due, SIGKILL api, worker,
     backup and metadata-db and remove the database and home volumes.
  4. Start an empty database, run the `restore` service, bring the stack up and read the surviving
     cases back.
  5. Report:
     * **RTO**: from the start of the restore until the API answers with the restored data.
     * **Data-loss window**: from the first acknowledged write that was lost to the crash.
     * **Profile worst case**: the interval plus the longest backup.
  6. The drill fails when a write acknowledged before the restored snapshot is missing, or when the
     restored writes are not a prefix of the acknowledged ones.
* `drill-backup` / `drill-restore`: the existing NFR-19 drill, reused unchanged.

## Runs

| Run | Trigger, commit | Runner CPU (latency job) | Conclusion |
|---|---|---|---|
| [51050218231](https://github.com/ElmarNazarov/BugClone/actions/runs/51050218231) | push to `verify/ops-targets-strict`, 9384d42 | AMD EPYC 9V45 | success, all jobs |
| [51053070029](https://github.com/ElmarNazarov/BugClone/actions/runs/51053070029) | push to `verify/ops-targets-strict`, da7a003 | AMD EPYC 9V45 | success, all jobs |
| [51056038202](https://github.com/ElmarNazarov/BugClone/actions/runs/51056038202) | `workflow_dispatch` on `verify/ops-targets-strict`, da7a003 | AMD EPYC 9V45 | success, all jobs |

Both commits are the feature branch `feat/ops-targets-strict` plus one commit that only adds the
`push` trigger for the verification branch, which was deleted afterwards.

* **9384d42** is the branch before a history clean-up. The clean-up folded three follow-ups into
  their commits: a test that downgrades past the new migration, a static Compose test, and the
  removal of a stale comment in `compose.backup.yaml`. The product code is the same as at da7a003.
* **da7a003** is the branch with the plan and documentation commits. Later commits add only this
  record, its raw data and the CHANGELOG.

### Experiment that chose the design

Run [51045747720](https://github.com/ElmarNazarov/BugClone/actions/runs/51045747720) (temporary branch, since deleted) measured the strict profile only, on one
Intel Xeon 6973P-C runner, against variants of the stack at the same commit:

| Variant | p50 ms | p95 ms | p99 ms | req/s |
|---|---|---|---|---|
| 1 API worker | 139.561 | 447.187 | 693.669 | 227.09 |
| 1 API worker, access log off | 140.13 | 448.716 | 700.782 | 228.66 |
| 1 API worker, pool pre-ping off | 142.989 | 439.705 | 698.58 | 227.5 |
| 2 API workers | 122.065 | 195.218 | 274.635 | 322.66 |
| 3 API workers | 97.932 | 189.168 | 272.31 | 330.94 |
| 1 API worker (repeat) | 142.347 | 444.893 | 669.335 | 226.22 |

* Turning off the access log or the connection pre-ping changed nothing measurable.
* A second worker process cut p95 by more than half; a third added little on 4 vCPU.
* The experiment used the in-process rate limiter, which is not valid with several workers. The
  measured runs below use the shared database limiter, which adds one statement per request.

## Results against the targets

### Read API p95 ≤ 500 ms at 50 concurrent clients (strict profile decides)

10 000 measured requests per profile and run.

| Run | Profile | p50 ms | p95 ms | p99 ms | worst endpoint p95 ms | req/s | errors |
|---|---|---|---|---|---|---|---|
| 51050218231 | interactive (informational) | 9.928 | 24.307 | 49.527 | 26.538 | 90.88 | 0 |
| 51050218231 | saturation (acceptance) | 139.876 | 284.011 | 349.313 | 294.286 | 288.54 | 0 |
| 51053070029 | interactive (informational) | 7.306 | 12.963 | 21.106 | 13.727 | 90.88 | 0 |
| 51053070029 | saturation (acceptance) | 143.496 | 281.405 | 369.628 | 293.929 | 281.86 | 0 |
| 51056038202 | interactive (informational) | 6.046 | 9.938 | 13.676 | 11.513 | 90.89 | 0 |
| 51056038202 | saturation (acceptance) | 124.047 | 228.945 | 295.498 | 249.673 | 331.33 | 0 |

* **Strict profile p95: 284.011, 281.405 and 228.945 ms**, all within 500 ms. The worst endpoint
  was at most 294.286 ms, and there were no errors.
* **Limitation:** all three runs got the same runner CPU model (AMD EPYC 9V45). In the first record,
  the strict profile was worst on AMD EPYC 7763 runners (p95 749 ms with one process, about 133 req/s),
  and none of these runs drew that model. The weekly and pull-request runs of the workflow will show
  whether 2 workers are enough there too.

### Worker lease recovery ≤ 5 min, with the killed worker's sandboxes removed

| Run | Killed in | Heartbeat unhealthy after | Lease taken over after | Run terminal after kill | Killed worker's sandboxes left when the run ended | All removed after kill | Left at the end | Final | Verified runs | Duplicate oracle keys | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 51050218231 | SEARCHING | 59.19 s | 43.896 s | 64.847 s | 3 containers, 1 network, 1 volume | 267.119 s | none | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |
| 51053070029 | SEARCHING | 56.746 s | 42.29 s | 70.277 s | 0 containers, 0 network, 0 volume | 75.333 s | none | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |
| 51056038202 | SEARCHING | 57.462 s | 43.183 s | 70.955 s | 0 containers, 0 network, 0 volume | 75.17 s | none | COMPLETED VERIFIED_REPRODUCTION | 1 | 0 | PASS |

* Lease takeover took 42–44 s and the run completed with one verified reproduction, as before.
* **Orphan cleanup:** in every run the killed worker's containers, network and lease volume were
  removed, and its sandbox row is `CLEANED`.
  * In runs 51053070029 and 51056038202 they were already gone when the measurement first checked
    after the run ended, 75 s after the kill. The artifacts do not record whether the takeover path
    or a reaper pass removed them.
  * In run 51050218231 they were still present when the run completed, and the reaper removed them
    267 s after the kill. The reaper runs every 300 s, so this path can take up to about 6 minutes
    after a kill.
  * Either way they are removed. The workflow allows 420 s.

### Production-grade backup profile: RPO ≤ 15 min, RTO ≤ 2 h

| Run | Backup interval observed | Crash after the restored snapshot | Writes acked / restored / lost | Restored writes a prefix, acked-before-snapshot writes lost | Data-loss window | Profile worst case | RTO (restore start to API serving the restored data) | Verdict |
|---|---|---|---|---|---|---|---|---|
| 51050218231 | 300 s | 280.394 s | 283 / 144 / 139 | yes, none | **280.618 s** | 300 s | **21.158 s** | PASS |
| 51053070029 | 300 s | 280.721 s | 282 / 144 / 138 | yes, none | **279.974 s** | 300 s | **21.425 s** | PASS |
| 51056038202 | 300 s | 280.626 s | 282 / 143 / 139 | yes, none | **281.333 s** | 301 s | **22.208 s** | PASS |

* **Measured RPO, as the data-loss window: 280.618, 279.974 and 281.333 s** (target ≤ 900 s).
  * The drill crashed the stack about 280 s after the last snapshot started, near the profile's
    worst case.
  * Every write acknowledged before that snapshot started was restored. Every lost write was
    acknowledged after it.
* **Measured RTO: 21.158, 21.425 and 22.208 s** (target ≤ 7200 s). This covers the restore service, an empty
  database and `compose up --wait`. Building images is not included.
* Snapshot times are recorded with 1 s resolution, so a backup duration of 0–1 s means "under one
  second" on this small dataset. The profile worst case is the 300 s interval plus that duration.

### NFR-19 drill (unchanged method, separate runners)

| Run | Backup CLI wall s | Restore CLI wall s | RTO (restore start to verified service) | Write-to-snapshot gap | Late write absent |
|---|---|---|---|---|---|
| 51050218231 | 1.986 | 2.239 | 3.062 s | 0.289 s | yes |
| 51053070029 | 1.782 | 2.702 | 3.518 s | 0.4 s | yes |
| 51056038202 | 1.446 | 2.327 | 3.258 s | 0.337 s | yes |

## Open points (for the maintainer)

* **Profile choice.** The strict 50-in-flight profile now decides. This record asks the maintainer
  to confirm that reading of §19.7, in place of the paced profile the first record proposed.
* **Runner coverage.** See the limitation under the latency results: no AMD EPYC 7763 runner was
  drawn in these three runs.
* **The RPO target applies to the Compose profile.** For Helm deployments the operations guide
  points to the database's continuous archiving. No Helm RPO drill was run.
* **Off-host copies.** The backup volume lives on the same Docker host. Copying backups elsewhere is
  documented, not automated.

## Raw data

[`data/stage-28-ops-targets-strict-2026-12-22/`](data/stage-28-ops-targets-strict-2026-12-22/):

* One folder per run (`run-<id>/`):
  * `ops-api-latency.json` and `.md`, `latency-run.json`, `latency-host.txt`;
  * `lease-recovery.json` (timeline, kill, leftovers when the run ended and at the end, orphan
    removal time) and `lease-host.txt`;
  * `backup-drill.json` (backups, crash, acknowledged and restored writes, RPO and RTO) and
    `backup-host.txt`;
  * `backup.json` and `restore.json` (NFR-19 drill).
* `experiment-run-51045747720/`: the six variants above.

The drill hand-off archive and the seeded ids are not committed.
