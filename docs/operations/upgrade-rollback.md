# Upgrade and rollback

Schema migrations are forward-only. The `migrate` service (Compose) or the migration job (Helm)
moves the metadata database to the new head before the API starts. An older API does not become
ready on a newer schema (`/readyz` reports the migrations as not at head), and an older `migrate`
cannot find the newer revision. A rollback is therefore always **old images + the backup taken before the upgrade**, never
a downgrade migration on live data.

## Before you start

1. Read the changelog of the target version for breaking changes, new required settings and
   capsule format changes.
2. Record what runs now:

   ```sh
   docker compose -p bugclone -f infrastructure/compose/compose.local.yaml images
   docker image inspect --format '{{.Id}} {{index .RepoTags 0}}' bugclone/api:dev bugclone/worker:dev
   ```

3. Let running work finish. Open the web UI (Runs) or list the runs of each case with
   `bugclone run list --case <id>`. Runs in `WAITING_APPROVAL` or `WAITING_INPUT` survive an upgrade
   (the worker resumes them); runs in progress are retried idempotently by the new worker, which
   costs time but not correctness.
4. Take a backup and keep it until the upgrade is verified: [Backup and restore](backup-restore.md).
   Check that the files exist and are not empty before you continue.

## Upgrade: local Compose stack

1. Build or pull the new images with an explicit tag (never `latest`):

   ```sh
   uv run python scripts/dev/build_images.py --tag 0.11.0
   ```

2. Point the stack at them and restart it. `just up` runs `docker compose up --detach --wait`:
   `migrate` applies the migrations, then the API, worker, web and MCP services start and must
   become healthy.

   ```sh
   export BUGCLONE_API_IMAGE=bugclone/api:0.11.0 BUGCLONE_WORKER_IMAGE=bugclone/worker:0.11.0 \
          BUGCLONE_WEB_IMAGE=bugclone/web:0.11.0 BUGCLONE_MCP_IMAGE=bugclone/mcp:0.11.0 \
          BUGCLONE_RUNNER_IMAGE=bugclone/runner:0.11.0
   just up
   ```

3. Verify:
   * `just stack-status` reports every service `running`/`healthy` and `ready: True`;
   * the migration log ends with the new schema revision:
     `docker compose -p bugclone -f infrastructure/compose/compose.local.yaml logs migrate`;
   * a capsule exported before the upgrade still downloads and verifies (FT-22):
     `bugclone capsule download <capsule-id> --output old.bcz` checks the archive against the
     manifest hash the API recorded and deletes it when it does not match;
   * on a separate test stack, `BUGCLONE_STACK_PROJECT=bugclone-upgrade-check just up` followed by
     `just demo --yes` runs the whole flow on the new images (then `just down --volumes` for that
     project).

## Upgrade: team overlay and Helm

* Team overlay (`compose.team.yaml`): the same steps with both compose files. The Temporal worker
  drains activities on `SIGTERM`; Temporal retries them on the new worker.
* Helm: `helm upgrade bugclone infrastructure/helm/bugclone -f <your values> --set image.tag=<tag>`.
  The migration job runs as a pre-upgrade hook; the upgrade stops if it fails, and the old pods keep
  serving. Check `kubectl rollout status` for the api, worker, web and mcp deployments.

## Rollback

Roll back when the new version does not become healthy, the migration fails, or verification finds
a regression.

1. Stop the stack and keep its volumes for diagnosis: `just down` (without `--volumes`).
2. If the migration did **not** run (the `migrate` log shows the old revision), start the old images
   again: set the `BUGCLONE_*_IMAGE` variables back (or unset them for `:dev`) and run `just up`.
3. If the migration ran, the database is at the new revision and the old API refuses it. Restore the
   pre-upgrade backup into fresh volumes with the old images, following "Restore: local Compose stack"
   in [Backup and restore](backup-restore.md). The volumes of the failed upgrade are deleted in that
   procedure; export anything you still need from them first.
4. Verify as after an upgrade, with the old version.
5. Helm: `helm rollback bugclone <revision>` restores the old pods only. If the migration job ran,
   restore the database from the pre-upgrade backup before the rollback.

Work done between the backup and the rollback (new cases, runs, approvals) is lost; this is the RPO
of the upgrade. Plan the upgrade window accordingly.
