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

**Waiting commands for other resources:**

| Command | 0 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|
| `experiment run --wait`, `experiment wait` | `COMPLETED` | — | `FAILED` | `POLICY_DENIED` | `CANCELLED`, `BUDGET_EXHAUSTED`, timeout |
| `fix create --wait`, `fix wait` | `PROPOSED`, `REJECTED` | `NEEDS_INPUT`, unknown status | `FAILED` | — | timeout |

A timeout exits 15 and the remediation names the command that continues waiting
(`bugclone experiment wait <id>`, `bugclone fix wait <id>`, `bugclone discover wait <id>`); the
resource keeps going on the server.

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
| projects | `project create/list/show/update/delete/retention-run [--dry-run]`, `project member list/set/remove` |
| sources/artifacts | `source add/list/show`, `artifact list/upload/show/masked-view/download/link` (`artifact list --project --role --status --classification`) |
| cases | `case create/list/show/update/delete/attach/artifacts/analyze/observations/hypotheses/compare/fix-proposal` (`case compare --expected --actual --mask x0,y0,x1,y1 --threshold`) |
| visual laboratory | `visual timeline/ground/correct/overlays` (`visual ground --text --selector --frame`, `visual correct <obs> --action confirm/reject/replace-text/set-bbox`, `visual overlays --frame --mask --expected-frame --actual-frame --threshold`) |
| conflicts | `conflict list [--unresolved]`, `conflict resolve <case> <conflict> --trust visual/machine/reported/both [--note]` |
| plans | `plan <case-id>` (= `plan analyze`), `plan show`, `plan submit --file` |
| approvals | `approval list --case/--project [--status --type]`, `approval show/review` (alias `approvals`) |
| runs | `run <case-id>` (= `run start`), `run show/list/wait/events/cancel/retry/resume/datasets/oracle-results/report` (`run list --case/--project [--status --kind]`, `run resume --reason`); top-level `events`, `cancel`, `report`, `export` |
| capsules | `capsule inspect/verify/extract/verify-signature` (local), `capsule show/manifest/request/download/replay/signing-key/verify-signature` (server), `replay [--source DIR --allow-dependency-egress]`, `verify-fix` |
| discovery | `discover run/list/status/wait/findings/coverage/pause/resume/cancel/finding/review/reproduce`, `discover schedules list/create` (alias `discovery`), `invariant list/create` (`discover list --status`, `discover findings --status --severity`, `invariant list --review-status --invariant-id`) |
| fix proposals | `fix create/list/show/wait/reject/pull-request` (alias `fix-proposal`) |
| platform | `adapters list/validate [--project]`, `experiment run [--wait --fault FILE --variant S=IMAGE --baseline-ref --variant-ref --browser]/list/status/wait/cancel`, `integrations configure/test/list/show/delete/publish/publications/publication`, `workers list/pools/health`, `audit list/export`, `github import/publish` |

**Lists.** Every list command takes `--limit` (1-100; `events` 1-1000), `--cursor` and `--all`, and with
`--json` prints `{"items": [...], "next_cursor": ...}`. Without `--json` a table is printed and
`(more: --cursor ...)` goes to stderr when another page exists.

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
- CPU threads and memory against the NFR-01 profiles: the reference profile (Linux 8 CPU threads,
  32 GiB RAM, 100 GB free disk) is reported; below the small demo profile (4 threads / 16 GiB) the
  row is `experimental` with a remediation. A small host is a warning, never a failed `doctor`.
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
- Requests the capsule and waits until it is built (artifact plus `EXPORT_CAPSULE` approval) or
  blocked by the privacy gate (blocked: `{"exported": false, ...}`, exit 14).
- The decision follows the export approval's **status** (the API keeps `pending_approval_id`
  after the decision): `PENDING` prints `{"exported": false, "approval": ...}`, names
  `bugclone approval review <id>` and exits 14, or with `--wait-approval` polls until a human
  decides; `APPROVED` downloads (the download consumes the single-use approval); `REJECTED`,
  `EXPIRED`, `SUPERSEDED` and `CONSUMED` surface the SDK's typed errors (exit 14 or 13).
- The download is verified with `bugclone_capsule` against the server's manifest hash. A file
  that fails verification is deleted, and `export` exits 14 (T-16).

**`replay <file.bcz|dir>`.**
- Verifies the capsule locally first, with optional `--public-key` / `--require-signature`. An
  invalid capsule exits 14 with code `INTEGRITY_ERROR`.
- Then lazily imports `bugclone_orchestrator.replay_capsule`. If the orchestrator is missing,
  `replay` exits 13 with remediation.
- `--source DIR` hands the application source to a workspace-snapshot capsule that carries no
  source archive (the directory must exist); `--allow-dependency-egress` is the user's explicit
  consent to network access for dependency downloads while the image is built (announced on
  stderr; the replay itself stays offline). Both are local-only: a server replay with
  `--allow-dependency-egress` exits 13 (server egress needs a human-approved
  `ENABLE_DEPENDENCY_EGRESS` approval).
- A blocked replay (for example `SOURCE_REQUIRED`) prints its message and remediation on stderr.
- `replay <capsule-id>` runs a server-side replay instead.

**Signatures (TH-12).**
- `capsule signing-key [-o key.json]` shows the deployment's Ed25519 public key (checking that
  its id matches its fingerprint) and pins it to a file for offline use.
- `capsule verify-signature <file.bcz|dir|capsule-id> [--key key.json|key.pem]
  [--manifest-hash]` verifies the manifest signature locally (the API key is fetched only when no
  `--key` is given). Exit 0 when it verifies, 14 otherwise (`unsigned`, `key_mismatch`,
  `bad_signature`, `hash_mismatch`), 13 when `cryptography` is not installed.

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
- **Local replay kwargs.** The CLI passes only the parameters that the orchestrator's
  `replay_capsule` signature accepts, out of: `repetitions`, `profile`, `work_dir`, `home`,
  `timeout`/`timeout_seconds`, `public_key_pem`, `require_signature`, `expected_manifest_hash`,
  `source`, `allow_dependency_egress`. Optional tuning parameters an older orchestrator lacks are
  dropped, but `--source` and `--allow-dependency-egress` change *what* is replayed: when the
  installed orchestrator does not accept them the CLI exits 13 (`BACKEND_UNAVAILABLE`) instead of
  silently replaying without them. It reads `verdict` and `status` from the result, or from a
  nested `report`, `run` or `result` mapping. Pydantic models and dataclasses are converted.
- **`gc` leaves Docker resources alone.** Containers, networks and volumes belong to the runner's
  labelled reaper, so a CLI heuristic cannot delete user resources.
- **`adapters validate`** exits 13 when the server reports the adapter as `unsupported` or
  `blocked`. When the server answers with an `approval_id` (a third-party adapter whose
  installation needs a human approval, TH-07) it prints the result, names
  `bugclone approval review <id>` on stderr and exits **14**: nothing is installed yet.
- **Commands that only *request* an approval exit 0** and print the approval with a hint on
  stderr: `fix pull-request`, `integrations publish`, `github publish`, `plan submit`,
  `discover reproduce`. The request succeeded; a human decides with `approval review`.
- **`discover reproduce`.** The SDK returns `FindingReproduceOut` (contract 0.11). The CLI uses
  the `approval_id` and `plan_id` it names; an API that predates 0.11 answers with the finding,
  and the CLI then looks for the plan `discovery-<finding id>` among the case's `LAUNCH_PLAN`
  approvals. It prints `{finding, finding_id, case_id, run_id, plan_id, approval, deduplicated,
  handoff_status, status}`, where `status` is `approval_required` (pending), `plan_<status>`
  (already decided), `queued` (a run was started without approval) or `handed_off`.
- **`fix create` / `case fix-proposal`.** Generation is asynchronous (the API answers `PENDING`);
  `--wait` polls until a final status. `case fix-proposal` is kept for compatibility and never
  waits. A diff is never applied by the CLI; `fix pull-request` asks for a draft PR that needs a
  `CREATE_PULL_REQUEST` approval.
- **`integrations publish`** builds the typed target from flags (`--kind issue-comment --repo
  --item`, `--kind check-run --repo --head-sha [--name --conclusion --details-url]`, `--kind
  chat-message [--channel]`) and validates it locally (exit 13 on a missing or malformed field) so
  that no request carries a half-built target.
- **`case compare --mask`** takes normalized `x0,y0,x1,y1` boxes (0..1, x0<x1, y0<y1) and rejects
  a malformed box before any request (exit 13).
- **`approval list`** needs exactly one of `--case` or `--project`; `--status` and `--type` work
  with both (server-side filters; the SDK re-checks the page so an older API cannot leak other
  states). `--all` reads every page through `bugclone_sdk.paging.collect`.
- **`run list`** needs exactly one of `--case` or `--project`; `--status`/`--kind` only with
  `--project` (the case route has no filters).
- **`artifact link`** prints an absolute URL on the API origin (the SDK resolves the API's
  relative link), so the output can be passed to any HTTP client.
- **`integrations test`** exits 13 when `ok` is false.
- **`workers health`** exits 13 when no worker is healthy.
- **UTF-8 output.** On a non-UTF-8 console (Windows cp1252), stdout and stderr are reconfigured
  to UTF-8, so JSON and reports are always UTF-8.
- **`visual correct` and `conflict resolve` are human decisions by the caller.** They carry the
  caller's identity (the API records the author) and never set a verdict; the API refuses them
  for service principals. Inputs are validated against the domain models before any request
  (`--bbox`/`--mask` boxes, correction actions, trust values), exit 13 otherwise.
- **Typed experiments.** `experiment run --fault FILE` reads a YAML/JSON `FaultProfile`;
  `--variant`, `--baseline-ref` and `--variant-ref` are validated against `ExperimentCreate`
  (pinned images only, no `latest`, kind-specific fields) before the request. The legacy free-form
  `--fault-profile` JSON is still accepted.
- **`run resume`** asks the API to continue a `WAITING_INPUT` run (409 otherwise, exit 13); the
  reason is capped at 500 characters like `RunResume`. The worker moves the run on.
- **`doctor` resource checks** never fail the command: below the NFR-01 small profile the row is
  `experimental` with a remediation, because demos still run on smaller hosts (performance
  targets are not met there).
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
  (`{run|campaign, outcome, expect, exit_code}`), the `export` result, the `discover reproduce`
  hand-off, the `conflict list` document (`{case_id, items}`), the `capsule verify-signature`
  document (`SignatureCheck.as_dict()` plus `target`), the `integrations delete` result and the
  `doctor` and `gc` documents.
- **`POST /discovery/findings/{id}/reproduce`** still answers with the finding in this API build
  (contract 0.11 publishes `FindingReproduceOut`); until it does, the LAUNCH_PLAN approval is found
  by its plan id in `scope.materials` (`discovery-<finding id>`, cut to 64 characters), an API
  implementation detail.
- **Evidence conflicts have no list route.** `conflict list` reads `conflicts` from
  `GET /cases/{id}/analysis` (contract 0.11 `AnalysisOut`).

## Cross-package requests

Resolved since wave 3 (no longer requested): `bugclone_api` `bootstrap`/`serve`,
`bugclone_orchestrator.replay_capsule` (with `source` and `allow_dependency_egress`) and its
`worker` command, case-approval `status`/`approval_type` filters, and the `io.bugclone.managed`
label on runner resources.

- **bugclone-api (wave 4):** answer `POST /discovery/findings/{id}/reproduce` with
  `FindingReproduceOut` (`approval_id`, `plan_id`), so clients need not search the case approvals.
- **bugclone-api (wave 4):** serve `GET /capsules/signing-key`, `/cases/{id}/visual-timeline`
  (+ `ground`, `corrections`, `overlays`) and `POST /cases/{case_id}/conflicts/{conflict_id}/resolution`;
  the commands exist and the real-API tests skip naming each missing route until then.

## Tests

- `tests/test_cli_*.py` mock the API with respx (request shapes, exit codes, states a live API
  cannot reach deterministically).
- `tests/test_cli_real_api.py` runs the commands against the **real** `bugclone_api` app served
  by uvicorn on an ephemeral loopback port (temp `BUGCLONE_HOME`, migrated SQLite, in-memory
  artifact store, synthetic data): paging, project filters, approval inbox, experiments, visual
  comparison with masks, fix proposals and the PR approval, integrations and publications,
  adapter validation with an install approval, a discovery campaign on the in-process
  warehouse replica through review and reproduce, typed case-approval filters, run resume
  (409, then a run paused in `WAITING_INPUT`), the masked artifact view and a retention dry run.
  The signing-key, visual-timeline and conflict-resolution commands skip with the missing route
  named while this API build does not serve them. Worker progress is simulated through the API's
  own services on the server's event loop. It needs the workspace venv (`uv sync --all-packages`)
  and skips cleanly without `bugclone_api` or `uvicorn`.

## Limitations

- **Live progress during a local `replay`** depends on the orchestrator. The CLI only prints
  start and end messages.
- **`up` (lite) is not a service manager.** Processes do not restart after a crash; `status`
  reports them as stopped.
