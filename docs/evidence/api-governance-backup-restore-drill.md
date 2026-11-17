# Evidence: backup/restore drill (FT-22, NFR-19, NFR-21)

**Run by:** an automated agent (Claude Code wave-3 implementer `api-governance`). These are raw measurements from
the agent's runs. They are not a maintainer review or approval.

**Report date:** 2026-11-16 (run time 00:39–00:46 UTC)

**Code:** branch `wave3/api-governance`, commit `ae1d745` (the drill test itself, `apps/api/tests/test_backup_restore.py`, is unchanged since `37b87c0`)

## Host (the documented reference infrastructure)

| Item | Value |
|---|---|
| OS | Windows 11 Pro 10.0.26300 (`platform.platform()` = `Windows-11-10.0.26300-SP0`), AMD64 |
| CPU | 20 logical CPUs (`os.cpu_count()`) |
| Python | 3.12.9 (uv workspace venv) |
| Metadata DB | SQLite (aiosqlite, WAL) at `{home}/bugclone.db` |
| Artifact store | `FilesystemCAS` under `{home}/cas` |
| Temp homes | pytest `tmp_path` (short temp directory, never `~/.bugclone`) |
| Docker (PostgreSQL variant only) | Docker Desktop, server 29.7.2; images `postgres:16-alpine` (server) and `postgres:16.16-alpine` (pinned `pg_dump`/`pg_restore` client) |

## What the drill does

The drill is `test_backup_restore_drill_measures_rpo_and_rto` in `apps/api/tests/test_backup_restore.py`, marked `slow`.

1. **Seed home H1.**
   - Run `bootstrap`, then start the API in process with the real ports (filesystem CAS, isolated upload validation, privacy scanner).
   - Through the REST API, create one project and one case, and queue one run.
   - Upload 40 synthetic text logs of 64 KiB each. Every upload gets a sanitized copy.
   - Move the run to `COMPLETED` with verdict `NO_REPRODUCTION`.
   - Request a capsule, store a synthetic 13,312-byte capsule archive as a `CAPSULE` artifact, and record it built with a `CapsuleManifest` (`capsules.record_built`).
   - Record the time of the last committed write.
2. **Back up while the API stays open:** `python -m bugclone_api backup --home H1 --out drill.bcbackup.tar` runs as a subprocess.
   - It uses SQLite's online backup API and archives the CAS and the signing key, with a sha256 manifest.
   - The plaintext owner token is excluded.
3. **Write after the snapshot:** create one more case through the API. This write must not appear in the restored home.
4. **Check that backup refuses to overwrite:** running the same backup command again exits with 2 ("already exists").
5. **Restore into a fresh home H2:** `python -m bugclone_api restore --from drill.bcbackup.tar --home H2` runs as a subprocess.
   - Restore requires an empty home.
   - It verifies every member's sha256 and size against the manifest, checks the schema revision and verifies every audit hash chain.
6. **Verify H2:** run `bootstrap` (which issues a new owner token), start the API on H2, then check:
   - `GET /api/v1/healthz` returns 200.
   - `GET /api/v1/capsules/{id}` returns 200 with the new token.
   - The recomputed `CapsuleManifest.manifest_hash()` equals the stored hash, which equals the hash recorded before the backup.
   - The sha256 of the capsule archive bytes read from the restored CAS equals the stored and original sha256.
   - The project audit chain verifies.
   - The counts are 1 project, 1 case and 81 artifacts; the run is `COMPLETED`; the post-snapshot case is absent.
7. **Measure:**
   - **RPO gap:** `snapshot_started_at` (from the backup manifest) minus the last committed write before the backup.
   - **RTO:** wall time from the start of the restore command until the restored service is verified (step 6).

**Dataset (synthetic only):**
- 1 project, 1 case, 1 run, 1 capsule
- 81 artifacts: 40 raw uploads, 40 sanitized copies and 1 capsule archive
- 44 audit events in the project chain
- 245 archive members: the DB snapshot, CAS objects, reference markers, refs JSON and `signing.key`

## Commands

```bash
BUGCLONE_DRILL_REPORT=<scratch>/drillN.json \
  uv run python -m pytest -q apps/api/tests/test_backup_restore.py::test_backup_restore_drill_measures_rpo_and_rto -p no:cacheprovider
```

The drill ran six times; every run passed (`1 passed`). Runs 1–3 used commit `37b87c0` and runs 4–6 used `ae1d745`. `ae1d745` only adds the opt-in `--exclude-restricted` flag, which the drill does not use.

## Raw measurements

The backup columns come from the backup CLI and the restore columns from the restore CLI. "CLI wall" includes Python process start-up; "inner" is the duration the command reports.

| Run | UTC time | Backup CLI wall (s) | Backup inner (s) | Archive (bytes) | Restore CLI wall (s) | Restore inner (s) | Restored (bytes) | RPO gap (s) | RTO (s) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 00:39:36 | 1.420 | 0.402 | 6,236,160 | 2.295 | 1.227 | 5,845,160 | 0.947 | 2.417 |
| 2 | 00:41:57 | 1.454 | 0.460 | 6,236,160 | 3.114 | 1.717 | 5,845,160 | 0.925 | 3.290 |
| 3 | 00:42:31 | 1.368 | 0.460 | 6,236,160 | 3.005 | 1.591 | 5,845,160 | 0.817 | 3.181 |
| 4 | 00:45:04 | 1.247 | 0.355 | 6,236,160 | 2.190 | 1.190 | 5,845,160 | 0.845 | 2.302 |
| 5 | 00:45:46 | 1.785 | 0.561 | 6,236,160 | 3.114 | 1.688 | 5,845,160 | 1.119 | 3.290 |
| 6 | 00:46:25 | 1.293 | 0.407 | 6,236,160 | 2.482 | 1.257 | 5,845,160 | 0.809 | 2.642 |

In all six runs:
- `manifest_hash_ok`, `archive_sha256_ok`, `audit_ok` and `token_rotated` were all `true`
- `missing_objects` was `0`
- the run was `COMPLETED`
- the post-snapshot case was absent

Seeding H1 took 24.5–33.8 s of each run. That time is not part of the RPO or RTO figures.

## How to read the numbers

**RPO (NFR-19 target: 24 h for metadata backups)**
- Every write committed before the snapshot started was present after the restore: no committed writes were lost.
- The one write committed after the snapshot was absent, as expected.
- The measured 0.81–1.12 s gap is the time between that last write and the backup command opening its snapshot. Most of it is Python process start-up.
- The RPO of a deployment equals the interval between backups. Running `backup` at least every 24 h meets the target. The backup is safe to run while the API and workers keep writing.

**RTO (NFR-19 target: 2 h on the local reference dataset)**
- Measured: 2.30–3.29 s, covering restore, verification, `bootstrap`, API start and the checks in step 6.
- This is far below the 2 h target for this dataset size. Restore time grows linearly with archive bytes (the hashes are streamed).

**Capsule compatibility (FT-22)**
- After the restore, the capsule's manifest hash recomputes to the value recorded before the backup.
- The capsule archive bytes are byte-identical (sha256).
- The capsule signing keys under `{home}/keys/` are archived and restored as files with verified hashes. This drill home had no orchestrator-generated key pair; the archiving of `keys/` is covered by `test_restore_refuses_existing_data_and_tampered_archives`.

## Related automated checks (same session)

| Command | Result |
|---|---|
| `uv run python -m pytest -q apps/api/tests/test_backup_restore.py -k "not drill"` | 3 passed |
| `uv run python -m pytest -q apps/api/tests/test_backup_restore_postgres.py` (docker) | 1 passed, about 5.4 s call |
| `uv run python -m pytest -q apps/api/tests/test_postgres.py` (docker) | 3 passed |

The three non-drill tests in `test_backup_restore.py` check that:
- restore refuses a non-empty home (and leaves it untouched)
- backup refuses to overwrite an existing file
- restore rejects a bit-flipped member, a smuggled `cas/../../evil.txt` member, a missing member and a tar that is not a backup
- a failed restore leaves no partial home
- the `--exclude-restricted` policy works
- the SQLite migration rehearsal passes: from head down to the previous revision and back to head, with run-scoped and case-scoped activity rows in place. The rehearsal checks the scope backfill and that the Alembic autogenerate comparison (`schema_diff`) reports no differences.

The PostgreSQL docker test checks that:
- the same rehearsal passes on PostgreSQL 16
- `pg_dump --format=custom` runs from the pinned `postgres:16.16-alpine` client image, because `psql`/`pg_dump` are not installed on this host
- `pg_restore` into a second, empty database reproduces the source's row counts, at the head revision, with verified audit chains
- restore into a database that is not empty is refused

## Limitations stated plainly

- The S3 artifact backend is not drilled. With S3, the backup contains only metadata and keys; the objects stay in the bucket, and bucket versioning or replication is the operator's backup. The manifest notes this.
- The drill restored onto the same host into a separate, fresh home. NFR-19 asks for a test restore on a separate environment; a cross-host restore was not run here.
- `--exclude-restricted` backups restore artifacts without their raw or restricted bytes, by design. The manifest counts them.
