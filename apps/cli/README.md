# bugclone-cli

The `bugclone` command (Master spec §10.2, §19.4, §21.8). It covers the CLI side of the
CLI/SDK/REST/UI parity (FR-40). Almost every command is a thin call through `bugclone_sdk`. Bug
Capsules are inspected, verified and extracted locally with `bugclone_capsule`.

```text
bugclone doctor
bugclone init --profile local-trusted
bugclone up                                  # lite: API + worker as local processes
bugclone project create --name demo
bugclone source add --repo ./demo-app --commit <sha> --project demo
bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
bugclone case attach <case-id> ./evidence.png --role screenshot
bugclone plan <case-id> --json
bugclone approval list --case <case-id>
bugclone approval review <approval-id>       # interactive terminal only
bugclone run <case-id> --data-mode synthetic-only --watch
bugclone status <run-id> --json
bugclone events <run-id> --follow
bugclone report <run-id> --format markdown
bugclone export <run-id> --output overshipment.bcz
bugclone capsule inspect overshipment.bcz
bugclone replay ./overshipment.bcz           # local, no API and no LLM
bugclone verify-fix ./overshipment.bcz --source <source-id>
bugclone discover run --project demo --spec discovery.yaml --wait
bugclone gc --dry-run
bugclone down
```

Run `python -m bugclone_cli` (or the `bugclone` console script) with `--help` on any command
to see its options. `bugclone exit-codes` prints the exit-code table.

## Global options

| Option | Meaning |
|---|---|
| `--api-url` / `BUGCLONE_API_URL` | API base URL. Default: `http://127.0.0.1:7460`. |
| `--token` | API token. Prefer `BUGCLONE_TOKEN` or `{BUGCLONE_HOME}/token`, because argv is visible to other local users. |
| `--home` / `BUGCLONE_HOME` | State directory. Default: `~/.bugclone`. |
| `--json` | Writes stable JSON to stdout: sorted keys, 2-space indent, ISO-8601 times. Also accepted on every sub-command. |
| `-q`, `--quiet` | No progress messages on stderr. |
| `--http-timeout` | Timeout per request, in seconds. |
| `--allow-insecure-http` | Allows plain HTTP to a non-loopback API. Without it, such an API is refused (NFR-25). |

**stdout and stderr.**
- stdout carries only the result: a JSON document, an NDJSON stream (`events --follow --json`), or
  human tables.
- Progress, warnings and errors go to stderr.

**Errors.** Every error prints `error: <message> [CODE] (request <id>)` and an optional `hint:`
line on stderr. With `--json`, stdout also gets an error document:

```json
{"error": {"code": "APPROVAL_REQUIRED", "message": "...", "request_id": "req-9",
           "details": {"approval_id": "ap-5"}, "remediation": "bugclone approval review ap-5",
           "exit_code": 14}}
```

The CLI never prints tokens, except `token create`. That command prints the new plaintext value
once on stdout and a warning on stderr. `token list` strips it.

## Exit codes (`bugclone_domain.enums.ExitCode`)

| code | meaning |
|---:|---|
| 0 | Success: a read, a verified fix, or the outcome chosen with `--expect`. |
| 10 | Defect reproduced: `VERIFIED_REPRODUCTION`, or a discovery campaign with a verified finding. |
| 11 | Passed where a failure was expected: `NO_REPRODUCTION`. |
| 12 | Different, unknown, flaky, candidate-only or inconclusive. Also a fix that was not verified (`REGRESSION_FOUND` or `INCONCLUSIVE`). |
| 13 | Infrastructure or configuration problem: API down, component missing, bad input, usage error, not found. |
| 14 | Denied: policy, permission, missing approval, or capsule integrity or signature failure. |
| 15 | Timeout, cancellation, exhausted budget or Ctrl-C. |

**Commands that report an outcome:**
- `run start --wait|--watch`
- `run wait`
- `replay`
- `verify-fix`
- `discover run --wait`
- `discover wait`

They print `{"run"|"campaign": ..., "outcome": ..., "expect": ..., "exit_code": n}`.

**`--expect`.**
- `--expect defect` turns 10 into 0. Use it in CI jobs that assert a bug is still reproducible.
- `--expect fix` turns 11 into 0. Use it to assert that a fix holds.

**Discovery gate (§21.8):**
- 10: at least one verified finding.
- 12: candidates only.
- 0: no findings.
- 13, 14, 15: infrastructure, policy or cancellation, as above.

## Command groups

| Group | Commands |
|---|---|
| system | `init`, `up`, `down`, `status [RUN_ID]`, `doctor`, `gc`, `version`, `profiles list`, `mcp serve`, `exit-codes` |
| identity | `me`, `capabilities`, `token create/list/revoke` |
| projects | `project create/list/show/update/delete`, `project member list/set/remove` |
| sources/artifacts | `source add/list/show`, `artifact upload/show/download/link` |
| cases | `case create/list/show/update/delete/attach/artifacts/analyze/observations/hypotheses/compare/fix-proposal` |
| plans | `plan <case-id>` (= `plan analyze`), `plan show`, `plan submit --file` |
| approvals | `approval list/show/review` (alias `approvals`) |
| runs | `run <case-id>` (= `run start`), `run show/list/wait/events/cancel/retry/datasets/oracle-results/report`; top-level `events`, `cancel`, `report`, `export` |
| capsules | `capsule inspect/verify/extract` (local), `capsule show/manifest/request/download/replay` (server), `replay`, `verify-fix` |
| discovery | `discover run/list/status/wait/findings/coverage/pause/resume/cancel/finding/review/reproduce`, `discover schedules list/create` (alias `discovery`), `invariant list/create` |
| platform | `adapters list/validate`, `experiment run/status/cancel`, `integrations configure/test`, `workers list/pools/health`, `audit list/export`, `github import/publish` |

## Local services

**`init`.**
- Creates `{BUGCLONE_HOME}` (mode 0700 on POSIX) and `logs/`.
- Runs `sys.executable -m bugclone_api bootstrap --home <home>` with `BUGCLONE_PROFILE`.
- Requires the bootstrap token at `{BUGCLONE_HOME}/token`. It prints only the token's location,
  never its value.
- On failure, the tail of the bootstrap output is shown with redactions: the token-file value and
  any `token|secret|password|api_key|authorization <value>` assignment.

**`up` (lite).**
- Starts `python -m bugclone_api serve --host H --port P`, and `python -m bugclone_orchestrator
  worker` unless `--api-only` is set, as detached processes.
- Each process gets a pid record (`logs/<name>.pid`, JSON) and a log (`logs/<name>.log`).
- Waits for `/readyz`. If a process exits early, `up` fails with the log path. If `up` fails, it
  stops whatever it started.
- `up` refuses an occupied port. It is idempotent for services that are already running.

**`down`.**
- Stops only processes whose pid record still matches the process creation time. A recycled pid
  is never signalled.
- Removes stale pid files.

**`up --compose` and `down --compose`.**
- Run `docker compose -f infrastructure/compose/compose.local.yaml up -d` / `down`. The file is
  found by searching upward from the current directory, or set with `--compose-file`.
- `status --compose` adds `docker compose ps`.

**`doctor`** prints a capability table and exits 13 when a required capability is missing. It
checks:
- Python
- the home directory
- disk space (< 5 GiB is blocked)
- the Docker engine, Compose v2 and the runner images (`BUGCLONE_RUNNER_IMAGE`, `BUGCLONE_BROWSER_IMAGE`)
- the `bugclone-engine` binary (`BUGCLONE_ENGINE_BIN`, `target/release`, `PATH`)
- Node.js
- the optional BugClone packages
- the API
- ports 7460, 7461 and 7462

**`gc`** is a dry run by default; `--execute` deletes. It deletes only inside `{BUGCLONE_HOME}`:
- stale pid files
- rotated logs that are not in use
- old `sandboxes/` and `snapshots/` entries, and only while no services are running

**`mcp serve`** runs `python -m bugclone_mcp serve --transport stdio|http [--host --port]`. The
token goes in `BUGCLONE_TOKEN` in the environment, never in argv.

## Approvals and capsules

**`approval review` is interactive only (T-21).**
- It refuses `--json`, `CI=…`, and a stdin or stdout that is not a TTY. Those cases exit 14.
  Scripts and agents cannot approve anything.
- The reviewer sees the scope, then types the first 12 hex characters of the scope hash. The
  decision is sent with `reviewed_scope_hash`, so a changed scope cannot be approved by accident.

**`export`.**
- Requests the capsule. If it is waiting on an approval or blocked by the privacy gate, `export`
  prints `{"exported": false, ...}` and exits 14.
- Otherwise it downloads the capsule and verifies it with `bugclone_capsule` against the
  server's manifest hash. A file that fails verification is deleted, and `export` exits 14 (T-16).

**`replay <file.bcz|dir>`.**
- Verifies the capsule locally first, with optional `--public-key` / `--require-signature`. An
  invalid capsule exits 14 with code `INTEGRITY_ERROR`.
- Then lazily imports `bugclone_orchestrator.replay_capsule`. If the orchestrator is missing,
  `replay` exits 13 with remediation.
- `replay <capsule-id>` runs a server-side replay instead.

## Decisions

- **Usage errors.** Bad options, missing arguments and unknown commands exit **13**, not click's
  default 2, so that every exit code comes from `ExitCode`. `--help` and a bare group exit 0.
- **Ctrl-C** exits 15.
- **`run <case-id>`, `plan <case-id>` and `status <run-id>`** are §10.2 shortcuts. A small
  `DefaultGroup` inserts the default sub-command when the first argument is not a sub-command.
- **Expected-failure semantics** follow §10.2: a reproduced defect exits 10, not 0, unless the
  caller states its expectation with `--expect`.
- **`verify-fix` exits 0 only for `VERIFIED_ON_PATCH`.** `--expect defect` also accepts
  `REGRESSION_FOUND`, which means the defect is still present.
- **Project references** accept an id, then a slug or name (resolved through the project list).
  An ambiguous or unknown reference exits 13.
- **Retries.** Mutating commands generate one Idempotency-Key per invocation, so SDK retries are
  safe. `run start --idempotency-key` lets CI make re-runs of a job idempotent (T-20).
- **Spec files** (`discover run --spec`, `plan submit --file`, `invariant create --file`,
  `adapters validate`) are YAML or JSON, capped at 4 MiB. Validation errors name fields and
  messages, never input values.
- **The local replay kwargs contract is unknown** (the orchestrator is wave 2). The CLI passes
  only the parameters that the function signature accepts, out of: `repetitions`, `profile`,
  `work_dir`, `home`, `timeout`/`timeout_seconds`, `public_key_pem`, `require_signature`,
  `expected_manifest_hash`. It reads `verdict` and `status` from the result, or from a nested
  `report`, `run` or `result` mapping. Pydantic models and dataclasses are converted.
- **`gc` leaves Docker resources alone.** Containers, networks and volumes belong to the runner's
  labelled reaper, so a CLI heuristic cannot delete user resources.
- **`adapters validate`** exits 13 when the server reports the adapter as `unsupported` or
  `blocked`.
- **`integrations test`** exits 13 when `ok` is false.
- **`workers health`** exits 13 when no worker is healthy.
- **UTF-8 output.** On a non-UTF-8 console (Windows cp1252), stdout and stderr are reconfigured
  to UTF-8, so JSON and reports are always UTF-8.
- **Process supervision on Windows.** `up` uses `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`,
  and `down` uses `taskkill /T /F`. The process creation time comes from `GetProcessTimes` via
  ctypes, with no third-party dependency. On POSIX: `start_new_session`, then `killpg` with
  SIGTERM and SIGKILL after a grace period, with the creation time read from `/proc`.

## Contract gaps

- **`python -m bugclone_api bootstrap --home <home>` and `python -m bugclone_api serve --host
  --port`.** The mission defines these entry points but no schema does. The CLI expects bootstrap
  to honour `BUGCLONE_PROFILE` and to write `{home}/token`.
- **`bugclone_orchestrator.replay_capsule(path, **kwargs)`.** The signature and result shape are
  not specified; see Decisions.
- **`python -m bugclone_mcp serve --transport stdio|http --host --port`** is assumed from §10.2.
- **The CLI-side JSON envelopes are local shapes, not published schemas:** the outcome document
  (`{run|campaign, outcome, expect, exit_code}`), the `export` result and the `doctor` and `gc`
  documents.

## Cross-package requests

- **bugclone-api:** provide `bootstrap --home` (writes `{home}/token`, honours
  `BUGCLONE_PROFILE`) and `serve --host --port` in `bugclone_api.__main__`.
- **bugclone-orchestrator:**
  - export `replay_capsule(path, *, repetitions=None, profile=None, work_dir=None, home=None)`
    that returns a mapping or model with `verdict` and `status`.
  - support `python -m bugclone_orchestrator worker`.
- **runner:** label every Docker resource (for example `io.bugclone.managed=true`) so that
  operators can clean up after crashed workers.

## Limitations

- **Live progress during a local `replay`** depends on the orchestrator. The CLI only prints
  start and end messages.
- **`up` (lite) is not a service manager.** Processes do not restart after a crash; `status`
  reports them as stopped.
