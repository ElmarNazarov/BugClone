# Runner image (`bugclone/runner:dev`)

This is the in-sandbox executor for `bugclone_runner`. It runs plan segments (http, sql_observe,
wait, event) and health probes from inside a sandbox's internal network.

- Build context: the repository root. `Dockerfile.dockerignore` admits only
  `packages/domain`, `workers/runner-launcher` and `constraints.txt`.
- Base image: `python:3.12.16-slim-trixie` (pinned by tag and digest, pending Debian security updates applied at build). Dependencies are pinned in
  `constraints.txt`: `httpx`, `psycopg[binary]`, `pydantic` and `pyyaml`.
- User: uid/gid 10001. `/in` and `/out` are owned by 10001, so the anonymous volumes the launcher
  attaches are writable even on a read-only root filesystem.
- Entrypoint: `python -m bugclone_runner.sandbox_exec`. The default arguments read
  `/in/plan.json` and `/in/context.json` and write `/out/receipt.json`.

Build it with either command:

```
uv run python -m bugclone_runner images build
docker build -f infrastructure/runner-images/runner/Dockerfile -t bugclone/runner:dev .
```
