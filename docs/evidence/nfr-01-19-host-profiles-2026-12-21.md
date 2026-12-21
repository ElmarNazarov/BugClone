# Automated agent record: NFR-01 small profile and NFR-19 PostgreSQL drill on GitHub-hosted runners

**Report committed** 2026-12-21

> **Automated agent record, pending maintainer acceptance.** The figures below come from the
> `host-profiles` workflow artifacts; nothing here accepts NFR-01 or NFR-19.
> Result: **NFR-19 pass** (PostgreSQL, restore on a separate clean runner);
> **NFR-01 partial** (the three Master §17 demo profiles pass on a 4-thread runner twice; the
> nominal 16 GiB runner exposes 15.6 GiB, below the literal 16 GiB threshold; `warehouse-crm`
> stays `CANDIDATE` as on the reference host).

| Field | Value |
|---|---|
| Requirements | NFR-01 (Master §13.1, small profile 4 threads / 16 GiB), NFR-19 (backup/restore, RPO/RTO), FT-22 |
| Workflow | `.github/workflows/host-profiles.yml` on branch `feat/nfr-01-19-host-checks-drill` |
| Runs | run 1: GitHub Actions run 50780581088 (small profile only; drill failed, see below); run 2: run 50784451596 (all jobs) |
| Runner | GitHub-hosted `ubuntu-latest`: Ubuntu 26.04.1, AMD EPYC 7763, 4 vCPU, MemTotal 16 759 390 208 bytes (15.6 GiB), Docker Engine 29.4.2, Compose 5.1.3 |
| Executed by | automated agent; not a maintainer review |
| Raw data | [data/host-profiles-2026-12-21/](data/host-profiles-2026-12-21/) |

## NFR-19: PostgreSQL backup and restore drill (run 2)

The backup half seeded the synthetic reference dataset (1 project, 1 case, 1 run, 1 capsule, 40 uploads,
81 artifacts of 64 KiB, 44 audit events) into a fresh `postgres:16-alpine` server, took
`bugclone backup` while the API stayed open, then wrote one more case after the snapshot. The archive
(5 355 520 bytes, sha256 `c2473420…a323`) went to a **different runner** as an artifact; the restore half
restored it into an empty PostgreSQL server and an empty home.

| Measure | Value | Target |
|---|---|---|
| Backup (CLI wall) | 1.337 s, 245 files | |
| Restore (CLI wall) | 2.16 s, 245 files | |
| RPO (last write to snapshot) | 0.308 s | ≤ 86 400 s |
| RTO (restore start to verified service) | 3.001 s | ≤ 7 200 s |
| Verified after restore | archive sha256 and manifest hash match; 1 project, 1 case, 81 artifacts, 44 audit events, audit chain ok, run COMPLETED, owner token rotated; the post-snapshot case is absent | |

Run 1 failed in the backup half: the runner's `pg_dump` is 18.7, the server 16, so the pinned
`postgres:16` client container was used, and on a native Linux engine it could not reach the server
published on 127.0.0.1 through `host-gateway`. Fixed on this branch (the client container uses
`--network=host` for loopback targets on Linux; unit test `test_pg_tool_container_reaches_a_loopback_server`).
Run 2 passed both halves.

Limits: the dataset is the synthetic reference set, not a production-size one; one drill on one day.

## NFR-01: small profile (4 threads / nominal 16 GiB)

`scripts/dev/small_profile.py` ran the demo cases on `compose.small.yaml` (worker concurrency 1,
cpuset 0-3). Image build: 290 s (run 2).

| Case | Run 1 | Run 2 |
|---|---|---|
| `demo-order-system` | VERIFIED_REPRODUCTION / fix VERIFIED_ON_PATCH / offline VERIFIED_REPRODUCTION, 98.9 s | VERIFIED_REPRODUCTION / fix VERIFIED_ON_PATCH / offline VERIFIED_REPRODUCTION, 114.4 s |
| `demo-api` | VERIFIED_REPRODUCTION / fix VERIFIED_ON_PATCH / offline VERIFIED_REPRODUCTION, 130.6 s | VERIFIED_REPRODUCTION / fix VERIFIED_ON_PATCH / offline VERIFIED_REPRODUCTION, 184.9 s |
| `demo-data-only` | VERIFIED_REPRODUCTION / fix VERIFIED_ON_PATCH / offline VERIFIED_REPRODUCTION, 335.8 s | VERIFIED_REPRODUCTION / fix VERIFIED_ON_PATCH / offline VERIFIED_REPRODUCTION, 493.3 s |
| `warehouse-crm` | **failed** at reproduce: CANDIDATE, negative control MATCHED_FAILURE, 151.4 s | **failed** at reproduce: CANDIDATE, negative control MATCHED_FAILURE, 213 s |

Resources, run 1: peak memory 0.508 GiB, peak CPU 1.635 threads, mean CPU 0.499, 175 samples, within the 16 GiB budget: true, leftovers: none.
Resources, run 2: peak memory 0.536 GiB, peak CPU 2.147 threads, mean CPU 0.591, 242 samples, within the 16 GiB budget: true, leftovers: none.

`bugclone doctor --json` (exit 0 both runs): `cpu` and `docker-cpu` 4 threads, **meets the small
profile**; `memory` and `docker-memory` 15.6 GiB, reported `experimental` "below the small profile";
`disk` 84.9 GiB free, below the 100 GB reference.

### Findings for the maintainer

1. **Memory threshold.** Master NFR-01 says 16 GiB; a runner sold as 16 GB exposes 15.6 GiB to the
   kernel, so doctor warns on it, and on most real 16 GB machines. The agent did not change the
   threshold (a requirement change); decide whether the small profile check should allow a tolerance.
2. **`warehouse-crm`** ends `CANDIDATE` in both runs for the same documented reason as on the
   reference host ([wave4-stack-demos-observability-backup.md](wave4-stack-demos-observability-backup.md)):
   the dataset negative control still matches. It is not one of the three Master §17 profiles; the three
   profiles (UI + API + PostgreSQL, API only, data only) verified end to end, fix verified and offline
   replay verified, in both runs. The workflow job is red only because of this case.
3. The 8-thread / 32 GiB reference profile was not run here (no such hosted runner on this account).
