# Upgrade guide: pre-release (0.x) to 1.0

Status: for release 1.0.0. No 0.x version was tagged; pre-release installs are source checkouts and
locally built images (product version 0.9.0). This guide describes the procedure and what is known to
stay compatible; an upgrade from 0.9.0 to a 1.0 build has not been performed yet.

## What changes and what does not

| Area | 0.9.0 | 1.0 | Action |
|---|---|---|---|
| REST API | `/api/v1` | `/api/v1`, frozen v1 surface ([baseline](../specs/026-benchmark-final-release/contracts/v1/README.md)) | none for clients built against 0.9.0 |
| CLI | exit codes 0, 10–15, `--json` | unchanged, frozen | none |
| MCP | tool contract `1` | unchanged, frozen | none |
| Capsules | `bugclone.capsule.v1` | `bugclone.capsule.v1` | 0.9.0 capsules verify; their replay needs the 0.9.0 adapters (below) |
| JSON schemas | `bugclone.*.v1` | unchanged identifiers | none |
| Database | Alembic revisions 0001–0005 | revisions added by 1.0, if any, are listed in its release notes | migrate (below) |
| Contract set | `CONTRACTS_VERSION` 0.13 | 1.0, set by the 1.0.0 release commit ([release procedure](operations/release.md#version-bumps-of-the-release-commit); clarification DEC-016) | none: identifiers of individual schemas do not change |

The contract freeze check fails any change to these surfaces that would break a 0.9.0 client, unless
the [deprecation register](../specs/026-benchmark-final-release/contracts/v1/deprecations.yaml) lists
it. The register is empty: no breaking change is planned for 1.0. If an entry is added before release,
this guide gets a section for it.

Versions older than 0.9.0 were never released and are unsupported. Upgrade them by following the same
steps; their databases migrate forward through the same revision chain.

## Before you upgrade

1. Read the CHANGELOG entry of the target version.
2. Make a backup and keep it until the upgraded install is verified
   ([backup and restore](backup-restore.md)):

   ```sh
   python -m bugclone_api backup --home "$BUGCLONE_HOME" --out /backups/bugclone-pre-1.0.bcbackup.tar
   ```

   The archive holds the metadata database, the filesystem artifact store and the keys; with the S3
   artifact backend, bucket versioning is the backup of the objects.
3. Let running runs and campaigns finish, or cancel them, before you stop the workers.

## Upgrade the installation

### Local Compose stack

```sh
git fetch --tags && git checkout v1.0.0   # once the tag exists
uv sync --all-packages --locked
just build-images                          # or pull the signed release images by digest
just up                                    # runs the migrate service before the API starts
just doctor
```

### Team Compose or Helm

Follow [Upgrades](operator-guide.md#upgrades) in the operator guide: pin the new image tag (never
`latest`), back up, then `docker compose … up -d` (the `migrate` service runs first) or `helm upgrade`
(the migration job runs as a pre-upgrade hook).

## Database migrations

* Migrations are Alembic revisions under `migrations/versions/`; `python -m bugclone_api bootstrap`
  (the `migrate` service) upgrades to the head revision before the API starts.
* Upgrades are forward: 0001 → 0002 → 0003 → 0004 → 0005 → any 1.0 revisions.
* Every revision has a downgrade. The rehearsal in `apps/api/tests/test_backup_restore.py` upgrades to
  head, downgrades to the previous revision, to 0003 and to 0002 with data in place, and upgrades again.
  Downgrades drop columns and tables added later (with their data), so the supported way back is to
  **restore the backup** taken before the upgrade, not to downgrade in place.

## Configuration

No removal or rename of an environment variable or Helm value is planned for 1.0. The contract freeze
check does not cover configuration, so the release notes of the target version are authoritative.
Settings introduced during 0.9.0 development, for example `BUGCLONE_RATE_LIMIT_BACKEND`, Helm
`worker.runner.mode` and `bootstrap.operatorToken.*`, are documented in the
[operator guide](operator-guide.md).

## Capsules

* Capsules exported by 0.9.0 use `bugclone.capsule.v1` and still verify with 1.0
  (`bugclone capsule verify`). Replay checks the exact adapter versions a capsule records (FT-24), and
  the built-in datastore adapters carry the product version, so 1.0 blocks the replay of a 0.9.0
  capsule with the remediation `install the datastore adapter <name> version 0.9.0`. Replay such a
  capsule from a 0.9.0 checkout, or reproduce the case on 1.0 and export a new capsule.
* Replay refuses a capsule with another `schema_version` before running anything
  (`UNSUPPORTED_SCHEMA_VERSION`).
* A capsule produced by a newer major version than the replaying tool gets the warning
  `NEWER_TOOL_VERSION`; upgrade the tool before trusting such a replay.
* Signatures stay valid: keep the public key of the signing key that exported the capsule
  ([offline replay](offline-replay.md)).

The [sample capsules](../examples/sample-capsules/README.md) were re-exported with 1.0.0 for that
reason; CI verifies and replays them.

## After the upgrade

1. `bugclone doctor` reports no `blocked` item.
2. Replay a known capsule, for example a sample capsule, and compare the verdict.
3. Run a restore drill on a separate host when convenient ([backup and restore](backup-restore.md)).

## Rolling back

Stop the stack, restore the pre-upgrade backup into a new, empty home
(`python -m bugclone_api restore --from <backup> --home <new home>`, plus `--database-url` for
PostgreSQL) and start the previous images. Backward compatibility runs one way: a capsule exported by
1.0 may use optional manifest fields that 0.9.0 does not know, so replaying newer capsules with 0.9.0
is not supported.
