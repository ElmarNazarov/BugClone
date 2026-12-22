# Backup and restore

BugClone's state is a home directory (`BUGCLONE_HOME`): the metadata database (SQLite, or PostgreSQL
in team mode), the content-addressed artifact store, the signing keys and the configuration. The
target is a metadata backup at least every 24 hours (RPO) and a restore of the reference dataset
within 2 hours (RTO) (Master §13.2, NFR-19). This page explains how to take a backup, restore it and
run a restore drill. The command reference is in the
[operator guide](operator-guide.md#backup-and-restore-commands).

## Take a backup

```sh
python -m bugclone_api backup --home "$BUGCLONE_HOME" --out /backups/bugclone-2026-12-20.bcbackup.tar
```

* The API and workers may keep running: SQLite is copied with its online backup API, PostgreSQL with
  `pg_dump --format=custom` (from `PATH` when its major version matches the server's, otherwise from the
  pinned `BUGCLONE_PG_TOOLS_IMAGE` when that matches, otherwise from `PATH` anyway; restore picks `pg_restore`
  the same way, because a newer client sends statements an older server rejects).
* The archive (`bugclone.backup.v1`) holds the database, the filesystem artifact store, `signing.key`,
  the capsule signing keys under `keys/` and a `MANIFEST.json` with the SHA-256 and size of every
  member and the time the snapshot started. The plaintext owner token is never included.
* An existing file is never overwritten (exit code 2).
* `--exclude-restricted` leaves raw and restricted objects (`PROJECT_RESTRICTED`, `SECRET_REF`, the
  quarantine) out; such a backup restores those artifacts without their bytes, and the manifest
  counts them.
* With the S3 artifact backend the backup contains metadata and keys only; bucket versioning or
  replication is the backup of the objects.

The `backup` command has no built-in schedule. Run it from cron, a systemd timer or your scheduler;
**the RPO of a deployment is the interval between backups**. The Compose stack has a scheduled
profile (`compose.backup.yaml`, a backup every 5 minutes by default, for the Master §19.7 target RPO
≤ 15 min): see [the Compose backup profile](operations/backup-restore.md#production-grade-backup-profile). Store backups like the home itself: they contain
restricted material and private keys (written with mode 0600 on POSIX).

## Restore

```sh
python -m bugclone_api restore --from /backups/bugclone-2026-12-20.bcbackup.tar --home /srv/bugclone-restored
python -m bugclone_api bootstrap --home /srv/bugclone-restored   # issues a new owner token
```

`restore` accepts only an empty or missing home (and, for PostgreSQL backups, an empty database given
with `--database-url`). It verifies every member's hash and size while extracting, refuses unlisted,
unsafe or missing members, checks the schema revision and verifies every audit hash chain. A failed
restore leaves no partial home. Old owner tokens are not restored; `bootstrap` issues a new one.

After a restore, capsules keep their manifest hashes and their archives stay byte-identical, so
capsules exported before the backup still verify against the restored deployment's signing key.

## Restore drill

Run a drill after every upgrade and at least quarterly, ideally on a separate host:

1. Take a backup of the running deployment and note the time of the last write you made before it.
2. Make one more change (for example, create a case) after the backup started.
3. Restore into a fresh home on the drill host and run `bootstrap`.
4. Start the API on the restored home and check: `GET /api/v1/healthz` answers 200; a known capsule's
   manifest hash and archive SHA-256 are unchanged; the project audit chain verifies; the change from
   step 2 is absent.
5. Record the RPO gap (snapshot start minus the last write before it) and the RTO (start of the
   restore until step 4 passed).

The automated drill `test_backup_restore_drill_measures_rpo_and_rto` in
`apps/api/tests/test_backup_restore.py` performs these steps on a synthetic dataset. Its recorded
runs (six runs, same host, SQLite and filesystem store) measured an RPO gap of 0.81-1.12 s and an RTO
of 2.30-3.29 s; see [the drill evidence](evidence/api-governance-backup-restore-drill.md). That record
is an automated agent measurement, not a maintainer acceptance, and it did not cover a cross-host
restore or the S3 backend.

## Related pages

[Operator guide](operator-guide.md#storage-backups-and-restore) ·
[Data governance and retention](data-governance.md) · [Capsule format](capsule-format.md)
