# Backup and restore

NFR-19 sets the targets: a metadata backup at least every 24 hours (RPO 24 h) and a restore within
2 hours on the reference dataset (RTO 2 h), with capsules still verifying after the restore (FT-22).
The RPO of an installation is the interval between two backups, so schedule the backup (cron, Task
Scheduler, a Kubernetes CronJob); BugClone has no built-in schedule.

## What to back up

| Data | Local Compose stack | Lite install (processes) | Team / Helm |
|---|---|---|---|
| Metadata: projects, cases, runs, approvals, audit chain, token digests | PostgreSQL in the `metadata-db` service (volume `<project>_metadata-db`) | SQLite `{BUGCLONE_HOME}/bugclone.db` | your PostgreSQL (`BUGCLONE_DATABASE_URL`) |
| Artifacts and capsules (content-addressed store) | `cas/` in the volume `<project>_bugclone-home` | `{BUGCLONE_HOME}/cas` | `fs` volume, or the S3 bucket (use bucket versioning) |
| Download-link signing key and capsule signing keys | `signing.key` and `keys/` in `<project>_bugclone-home` | `{BUGCLONE_HOME}/signing.key`, `keys/` | the Kubernetes secrets you configured |
| Workflow history | not used (local executor) | not used | Temporal database: optional, in-flight workflows only |

Never back up the token file (`{BUGCLONE_HOME}/token`): it holds a plaintext bearer token, and
`bootstrap` issues a new one after a restore. Backups contain restricted artifacts and private
keys: encrypt them at rest and keep them where only operators can read them.

## Lite install: `bugclone_api backup` / `restore`

The API package writes a consistent, verified archive of a whole home (SQLite online backup API or
`pg_dump --format=custom`, the content-addressed store, the keys and a SHA-256 manifest):

```sh
uv run python -m bugclone_api backup --home ~/.bugclone --out ~/backups/bugclone-$(date +%F).bcbackup.tar
```

* It is safe while the API and the worker keep writing; it never overwrites an existing file and
  never includes the plaintext token. `--exclude-restricted` leaves out restricted and
  secret-reference objects (those artifacts then restore without bytes).
* Restore into an **empty** home, then issue a new owner token:

  ```sh
  uv run python -m bugclone_api restore --from ~/backups/bugclone-2026-12-20.bcbackup.tar --home ~/.bugclone-restored
  uv run python -m bugclone_api bootstrap --home ~/.bugclone-restored
  ```

  `restore` verifies every member's hash and size, refuses unlisted or unsafe members, checks the
  schema revision and verifies every audit hash chain; a failed restore leaves no partial home.

Measured drill ([evidence](../evidence/api-governance-backup-restore-drill.md), six runs, synthetic
home with 81 artifacts and 44 audit events, 6,236,160-byte archive): backup 1.25–1.79 s wall time,
restore plus verification and API start 2.30–3.29 s (RTO), no committed write lost (RPO gap
0.81–1.12 s between the last write and the snapshot), capsule manifest hashes and archive bytes
identical after the restore.

## Local Compose stack

The API container ships neither `pg_dump` nor a Docker client, so the stack is backed up from the
host with two commands: a PostgreSQL custom-format dump taken inside `metadata-db`, and a tar of the
home volume through the pinned `postgres:16.16-alpine` image that the stack already uses. Run them
from the repository root; `P` is the compose project (default `bugclone`).

### Backup

```sh
P=bugclone
mkdir -p backups/$(date +%F)
docker compose -p "$P" -f infrastructure/compose/compose.local.yaml exec -T metadata-db \
  pg_dump -U bugclone -Fc bugclone > backups/$(date +%F)/bugclone-db.dump
docker run --rm -v "${P}_bugclone-home:/data:ro" -v "$PWD/backups/$(date +%F):/backup" \
  postgres:16.16-alpine tar -C /data --exclude=./token --exclude=./tmp --exclude=./locks \
  --exclude=./sandboxes -cf /backup/bugclone-home.tar .
```

* `pg_dump` takes one consistent snapshot while the stack keeps running. Take the dump first and the
  volume tar right after it: artifacts written in between exist in the store but are not referenced
  by the dump, which is harmless (content-addressed objects without a row are ignored).
* The excluded paths are the plaintext token and transient working directories of sandboxes.
* On Windows, run the commands in Git Bash with `MSYS_NO_PATHCONV=1` set, or write the volume mount
  as `-v "C:\path\to\backups\2026-12-20:/backup"` in PowerShell.

### Restore

Restore into **new, empty volumes**. The procedure deletes the stack's current volumes; if they still
hold anything you need, export it first or restore under another project name.

```sh
P=bugclone
B=backups/2026-12-20
just down --volumes                       # stops the stack and deletes its volumes and sandboxes
C="docker compose -p $P -f infrastructure/compose/compose.local.yaml"
$C up --detach --wait metadata-db         # empty database, created by the image
$C create                                 # creates the remaining containers and the empty home volume
$C exec -T metadata-db pg_restore -U bugclone -d bugclone --no-owner --exit-on-error < "$B/bugclone-db.dump"
docker run --rm -v "${P}_bugclone-home:/data" -v "$PWD/$B:/backup:ro" \
  postgres:16.16-alpine tar -C /data -xf /backup/bugclone-home.tar
just up                                   # migrate (idempotent), api, worker, web, mcp; checks the CLI token
```

`just up` keeps the CLI token in `{BUGCLONE_HOME}/token` when the restored database still accepts it,
and mints a new operator token otherwise. Use `BUGCLONE_STACK_PROJECT=<name>` with `just` when the
project is not `bugclone`.

### Verify

1. `just stack-status` shows every service healthy and `ready: True`.
2. The projects, cases and runs you expect are listed (`bugclone project list`, the web UI).
3. Capsule bytes survived: `bugclone artifact show <capsule artifact id>` reports `PUBLISHED` and the
   SHA-256 of the archive you exported before.
4. Capsule signing still works with the same key: request a fresh export of one run
   (`bugclone capsule request <run-id>`), approve it, download it and run
   `bugclone capsule verify <file> --manifest-hash <hash> --public-key <key.pem> --require-signature`
   with the public key you kept from before the backup
   (`docker compose -p "$P" -f infrastructure/compose/compose.local.yaml exec -T worker cat /var/lib/bugclone/keys/capsule-ed25519.pub.pem`).

Capsule export approvals are single-use. A capsule that was already downloaded before the backup
cannot be downloaded again with its consumed approval after the restore; request a new export, as in
step 4.

### Measured drill (Compose stack)

The report was committed on 2026-12-15. An automated agent ran this procedure against a throw-away stack
(`bctest-stack-ex3946a97a`, ephemeral ports) that held 4 projects with demo runs and two exported,
signed capsules. Host: Windows 11 Pro, Docker Desktop 29.7.2, 20 threads. Details:
[wave 4 stack evidence](../evidence/wave4-stack-demos-observability-backup.md).

| Step | Time | Size |
|---|---|---|
| `pg_dump -Fc` inside `metadata-db` | 0.65 s | 535,806 bytes |
| tar of the home volume (token and transient directories excluded) | 1.25 s | 4,555,264 bytes |
| `down --volumes`, then `metadata-db` up and healthy plus `create` | 8.42 s | |
| `pg_restore` | 2.21 s | |
| untar into the new home volume | 1.40 s | |
| `just up` (migrate, all services healthy, old CLI token accepted) | 20.84 s | |
| **restore start to a ready stack** | **32.9 s** | |

After the restore: 4 of 4 projects present; both capsule artifacts `PUBLISHED` with SHA-256 equal
to the archives downloaded before the backup, and exactly one CAS object for each; the capsule
signing public key byte-identical; a fresh export after the restore verified with
`--require-signature` against that key. The verification itself was run by hand and is not part of
the 32.9 s.

## Production-grade backup profile

Master §19.7 sets "RPO ≤ 15 min for configured production-grade backup profile" (NFR-19's 24 h is
the floor for every installation). The Compose overlay `compose.backup.yaml` is that profile for the
Compose stack: it adds a `backup` service that backs up the stack itself, so no host cron is needed.

```sh
docker compose -p "$P" -f infrastructure/compose/compose.local.yaml \
  -f infrastructure/compose/compose.backup.yaml up -d --wait
```

* **What one backup holds**: a directory `/backups/<UTC stamp>/` in the `<project>_bugclone-backups`
  volume with `bugclone-db.dump` (`pg_dump --format=custom`, one consistent snapshot),
  `bugclone-home.tar` (artifacts, capsules, signing keys; never the plaintext token, `tmp`, `locks`
  or `sandboxes`), `BACKUP` (format, the time the snapshot started, server version, interval) and
  `SHA256SUMS`. A backup is written to `<stamp>.partial` and renamed when complete; `LATEST` names the
  newest complete one.
* **Schedule**: one backup at start, then one every `BUGCLONE_BACKUP_INTERVAL_SECONDS` (default 300 s,
  allowed 60–86400). The newest `BUGCLONE_BACKUP_KEEP` backups are kept (default 288, one day).
* **RPO**: at most one interval plus the duration of one backup (every transaction committed before
  a snapshot starts is in it). With the default 300 s the worst case is about 5 minutes; keep the
  interval at or below 840 s to stay within 15 minutes.
* **Health**: the service is unhealthy when the newest backup is older than two intervals plus five
  minutes (`docker compose ps`, or your container monitoring).
* **Off-host copies**: the volume is on the same Docker host. For disaster recovery copy the newest
  backup elsewhere, for example
  `docker run --rm -v "${P}_bugclone-backups:/b:ro" -v "$PWD/offsite:/o" postgres:16.16-alpine sh -c 'cp -r "/b/$(cat /b/LATEST)" /o/'`,
  or point the volume at storage that is replicated. Backups contain restricted artifacts and private
  keys: encrypt them at rest.
* The service runs in the stack's own `postgres:16.16-alpine` image (pg_dump of the server's major
  version), reads the home volume read-only and keeps only `CAP_DAC_READ_SEARCH` (the home's files
  belong to the API user and some are private).

**Restore** into an empty database and an empty home volume (for example after the database and home
volumes were lost):

```sh
C="docker compose -p $P -f infrastructure/compose/compose.local.yaml -f infrastructure/compose/compose.backup.yaml"
$C up -d --wait metadata-db                  # a new, empty database volume
$C --profile restore run --rm restore latest  # or a stamp from: $C exec backup /bin/sh /opt/bugclone/bugclone-backup.sh list
just up                                       # or: $C up -d --wait (migrate issues a new bootstrap token)
```

`restore` checks every file against `SHA256SUMS`, refuses a database that has tables or a home that
has files, restores with `pg_restore --exit-on-error` and gives the restored home its owner and mode.

The drill of this profile (write every 2 s, crash shortly before the next scheduled backup with the
database and home volumes lost, restore the newest backup, measure the data-loss window and the RTO)
runs in the `ops-targets` workflow (`scripts/dev/ops_targets.py backup-drill`); results:
[stage 28 operational targets](../evidence/stage-28-ops-targets-2026-12-22.md).

## Team overlay and Helm

* Metadata: use your PostgreSQL service's continuous archiving (point-in-time recovery) or a
  scheduled `pg_dump -Fc`; restore with `pg_restore` into an empty database before the API starts.
* Artifacts: the `fs` store is a volume (snapshot it together with the dump, dump first); with S3,
  enable bucket versioning or replication. The `backup` archive then contains metadata and keys only.
* Temporal: back up its database only if in-flight workflows must survive; BugClone runs are
  resumable from the metadata database.
* Keys: restore the same Kubernetes secrets (download-link signing key, capsule signing key);
  rotating the signing key invalidates outstanding download links.
