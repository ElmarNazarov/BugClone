# Automated agent record: NFR-19 backup and restore drills re-run on main (2026-12-24)

**Report committed** 2026-12-24

> **Automated agent record, pending maintainer acceptance.** The figures come from the artifacts of the
> `host-profiles` and `ops-targets` workflow runs on `main`. Nothing here accepts NFR-19.
> Result: **pass**. In three drills a backup was restored into an empty PostgreSQL server and an empty
> home. Two of the drills restored on a separate runner. RTO was 2.4–22.8 s against the 2 h target. The
> metadata loss window was 0.29–281 s against the 24 h target.

| Field | Value |
|---|---|
| Requirement | NFR-19 (internal specification §13.2): RPO target 24 h for metadata backups, restore walkthrough RTO target 2 h on the local reference dataset; test the restore on a separate environment; raw/restricted backup policy is the user's decision, privacy and retention risks documented |
| Earlier records | [api-governance-backup-restore-drill.md](api-governance-backup-restore-drill.md) (2026-12-16, partial: SQLite, same host only), [nfr-01-19-host-profiles-2026-12-21.md](nfr-01-19-host-profiles-2026-12-21.md) (2026-12-21, pass on PostgreSQL with a separate runner; not linked in `requirements.yaml` until now) |
| Workflow runs | `host-profiles` [51582288703](https://github.com/ElmarNazarov/BugClone/actions/runs/51582288703) (jobs 159427073906 backup, 159427888944 restore); `ops-targets` [51582288769](https://github.com/ElmarNazarov/BugClone/actions/runs/51582288769) (jobs 159427074095 backup, 159429382699 restore, 159427073640 production-grade backup profile); all success |
| Tree | `main` at `b2c92213` (recorded by the runs as `ea871a15`; commit IDs follow the public history rewritten on 2026-12-24 (internal specification removed); the workflow runs record the pre-rewrite IDs); PRs #71 and #73, merged after it, change no product code |
| Runners | GitHub-hosted Ubuntu 26.04.1, 4 vCPU; every half of a two-runner drill ran on a different runner (runner IDs in the raw data) |
| Executed by | automated agent; not a maintainer review |
| Raw data | [data/evidence-refresh-2026-12-24/host-profiles-51582288703/](data/evidence-refresh-2026-12-24/host-profiles-51582288703/) (`backup.json`, `restore.json`), [data/evidence-refresh-2026-12-24/ops-targets-51582288769/](data/evidence-refresh-2026-12-24/ops-targets-51582288769/) (`restore.json`, `backup-drill.json`) |

## Drill 1 and 2: PostgreSQL backup on one runner, restore on another

`apps/api/tests/test_backup_restore_drill_postgres.py` in two halves. The backup half seeds the
synthetic reference dataset into a fresh `postgres:16` server: 1 project, 1 case, 1 run, 1 capsule,
40 uploads, 81 artifacts of 64 KiB and 44 audit events. It then takes `bugclone backup` while the API
stays open and writes one more case after the snapshot. The archive goes to a different runner as a
workflow artifact. The restore half restores it into an empty PostgreSQL server and an empty home and
checks the service.

| Measure | host-profiles | ops-targets | Target |
|---|---:|---:|---:|
| Archive | 5 355 520 bytes, 245 files | same | |
| Backup (CLI wall) | 1.61 s | (see raw data) | |
| RPO: last write to snapshot | 0.389 s | 0.291 s | ≤ 86 400 s |
| RTO: restore start to verified service | 4.648 s | 2.383 s | ≤ 7 200 s |
| Backup runner / restore runner | 1000006362 / 1000006374 | 1000006377 / 1000006383 | different |

Checked after both restores: the archive sha256 and the manifest hash match; 1 project, 1 case,
81 artifacts and 44 audit events are present; the audit chain is intact; the run is `COMPLETED`; the
owner token was rotated; the case written after the snapshot is absent.

## Drill 3: production-grade backup profile, crash and restore (ops-targets)

`scripts/dev/ops_targets.py backup-drill` on the Compose stack with `compose.backup.yaml` (a backup
every 300 s). Synthetic writes every 2 s. At 12:25:13Z, 280.6 s after the last scheduled snapshot,
`api`, `worker`, `backup` and `metadata-db` were killed and the `metadata-db` and `bugclone-home`
volumes deleted. The newest backup was then restored.

| Measure | Value | Target |
|---|---:|---:|
| RTO | 22.761 s | ≤ 7 200 s (NFR-19), ≤ 7 200 s (§19.7) |
| Data-loss window | 281.37 s (profile worst case 300 s) | ≤ 86 400 s (NFR-19), ≤ 900 s (§19.7) |
| Acknowledged writes | 282: 143 restored, 139 lost, all lost ones written after the restored snapshot; the restored writes are a prefix | |
| Writer errors | 0 | |
| Verdict of the script | PASS | |

## Documentation (review)

* [docs/backup-restore.md](../backup-restore.md) and the [backup and restore runbook](../operations/backup-restore.md)
  describe `bugclone backup`/`restore`, scheduling at least every 24 h, restoring onto another host,
  and `--exclude-restricted` for leaving raw and restricted objects out. They warn that backups contain
  restricted artifacts and private keys and must be stored like the BugClone home.
* [Data governance](../data-governance.md) covers retention. Per the internal specification, backups are the owner's
  policy, and the docs leave them to the owner.

## Result

All parts of NFR-19 are met: RPO and RTO are inside their targets by several orders of magnitude, the
restore was tested on a separate environment (another runner, empty server, empty home), and the backup
privacy and retention risks are documented. **NFR-19: pass** (automated agent result; acceptance is the
maintainer's step).

## Limits

* The dataset is the synthetic reference set, not a production-size one.
* The S3-compatible artifact backend was not part of these drills (filesystem CAS only).
