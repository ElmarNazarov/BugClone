# Incident cleanup

What to do when something is left behind or stuck. The examples use the local Compose stack with
the default project `bugclone` and worker id `local-worker`; replace them with your values
(`BUGCLONE_STACK_PROJECT`, `BUGCLONE_WORKER_ID`). Every sandbox resource carries the labels
`org.bugclone.executor_id=<worker id>`, `org.bugclone.run_id=<run>` and
`org.bugclone.expires_at=<time>`, so cleanup never needs container names.

Collect facts before you change anything:

```sh
just stack-status                                  # services, health, endpoints, readiness
docker compose -p bugclone -f infrastructure/compose/compose.local.yaml logs --tail 200 worker api
docker ps -a --filter label=org.bugclone.executor_id=local-worker \
  --format '{{.Names}}\t{{.Status}}\t{{.Label "org.bugclone.run_id"}}'
bugclone workers health
```

Logs never contain tokens or raw uploads; they may be attached to an internal ticket.

## A run is stuck

* `WAITING_APPROVAL` / `WAITING_INPUT` is not stuck: the run waits for a person. Review the pending
  approval (`bugclone approval list --case <case-id> --status PENDING`, then
  `bugclone approval review <id>`) or answer the missing input in the web UI. Sandboxes of a waiting
  run are removed by the reaper and recreated when the run resumes.
* A run in progress has a wall-clock budget (`Budgets.wall_seconds`) and ends `BUDGET_EXHAUSTED` by
  itself. To stop it earlier: `bugclone run cancel <run-id>`. The worker removes its sandboxes within
  60 seconds of the terminal state (NFR-13).
* A run whose worker died keeps its activity lease until the lease expires; the reaper of a live
  worker (every 5 minutes) then fails the activity and the run is retried or ends with an
  infrastructure error. Restart the worker to speed this up:
  `docker compose -p bugclone -f infrastructure/compose/compose.local.yaml restart worker`.

## Sandboxes are left behind

The worker's reaper removes expired sandboxes and those of terminal runs every 5 minutes. When the
worker is gone for good, or the stack was stopped with `docker compose down` instead of `just down`:

1. List what the worker left:

   ```sh
   docker ps -a --filter label=org.bugclone.executor_id=local-worker -q
   docker network ls --filter label=org.bugclone.executor_id=local-worker -q
   docker volume ls --filter label=org.bugclone.executor_id=local-worker -q
   ```

2. With the stack stopped, `just down` (or `uv run python scripts/dev/stack.py down`) removes exactly
   these containers, networks and volumes after `docker compose down`. It filters by the worker id
   label, so other stacks and other Docker workloads on the host are not touched.
3. With the stack running, prefer `bugclone run cancel` for the runs named by the
   `org.bugclone.run_id` labels; remove resources by hand only for runs that are already terminal:
   `docker rm -f -v <ids>`, then `docker network rm <ids>` and `docker volume rm <ids>`.

Images built for sandboxes are tagged `bc-<runtime id>-<service>:sandbox`; they are cache, not
state. Remove old ones with `docker image ls 'bc-*'` and `docker image rm`, never with a blanket
`docker system prune` on a host that runs other workloads.

## A token leaked

1. Revoke it at once: `bugclone token list` shows the ids (never the values), then
   `bugclone token revoke <token-id>`.
2. If the bootstrap or operator token of a local stack leaked, also mint a new one:
   `just stack-token` (it replaces `{BUGCLONE_HOME}/token` only when the old one no longer works).
3. Check what the token did: `bugclone audit list --project <id>` lists the actions of every
   principal, and `bugclone audit export` gives a hash-chained export for the incident record.
4. Capsule download links are signed and expire; rotating the signing key
   (`{BUGCLONE_HOME}/signing.key`) invalidates every outstanding link. Do this only when a link or the
   key itself leaked, because it also breaks links that people still need.

## The disk is full

1. See where the space went: `docker system df -v` (images, build cache, volumes) and, for a local
   home, `du -sh ~/.bugclone/*`.
2. Apply retention now instead of waiting for the schedule:

   ```sh
   docker compose -p bugclone -f infrastructure/compose/compose.local.yaml exec -T api \
     python -m bugclone_api retention --dry-run      # what would be deleted
   docker compose -p bugclone -f infrastructure/compose/compose.local.yaml exec -T api \
     python -m bugclone_api retention
   ```

   The lite install has `bugclone gc` (dry run by default, `--execute` deletes) for stale pid
   files, rotated logs and old sandbox and snapshot directories inside `{BUGCLONE_HOME}`.
3. Remove sandbox images and build cache that belong to BugClone (see above). The stack images
   (`bugclone/*`) and pinned third-party images are needed for the next start.

## Afterwards

* Record what happened, the run ids and the cleanup you did in the incident ticket.
* If cleanup failed (`bugclone_cleanup_failures_total` increased, alert `BugCloneCleanupFailures`),
  attach `docker ps -a --filter label=org.bugclone.executor_id=<worker id>` output and the worker log.
