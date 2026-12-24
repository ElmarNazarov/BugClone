# CLI reference

The `bugclone` command talks to the BugClone API (default `http://127.0.0.1:7460`, override with
`BUGCLONE_API_URL`). `bugclone replay`, `bugclone capsule inspect` and
`bugclone verify-fix` on a capsule work without the API and without any model provider.

## Conventions

* `--json` prints one stable JSON document to **stdout**; progress and diagnostics go to
  **stderr**. Without `--json` the output is meant for people and may change.
* Credentials come from `BUGCLONE_TOKEN`, from the token file `~/.bugclone/token` (written by
  `bugclone init`), or from the OS keyring. Tokens are never printed, logged or accepted as plain
  command-line arguments.
* Identifiers are opaque strings; copy them from previous output.
* Commands that start asynchronous work return immediately with a handle unless they document a
  wait (`replay`, `verify-fix`, `events --follow`).
* Actions that need a human decision (approvals, exports, deletion) cannot be automated with a bare
  `--yes`; agents receive `APPROVAL_REQUIRED` and a review link instead.

## Exit codes

| Code | Name | Meaning |
|---|---|---|
| 0 | `OK` | The operation succeeded (for `verify-fix`: the fix is verified). |
| 10 | `DEFECT_REPRODUCED` | Replay matched the expected failure — the bug is proven. |
| 11 | `PASSED_WHERE_FAILURE_EXPECTED` | The test passed where the original failure was expected. |
| 12 | `DIFFERENT_OR_UNKNOWN` | A different failure, an unknown result or a flaky signature. |
| 13 | `INFRA_OR_CONFIG` | Infrastructure or configuration problem (Docker, images, ports, health checks). |
| 14 | `DENIED` | Denied by policy, permissions or a missing approval. |
| 15 | `TIMEOUT_OR_CANCELLED` | Timed out or cancelled. |

Codes 13–15 are **operational failures**: they say nothing about the bug. Code 10 is a
**demonstrated defect**. In CI, `--expect defect` turns 10 into a successful step (and anything
else into a failure) and `--expect fix` does the same for 0 on `verify-fix`, while the JSON result
still carries the full verdict.

## Setup and lifecycle

| Command | Description |
|---|---|
| `bugclone doctor [--json]` | Checks Docker and Compose, host and Docker engine CPU threads and memory against the NFR-01 profiles (8 threads/32 GiB recommended, 4 threads/16 GiB small; warns below the small profile), free disk (100 GB recommended), ports, images, browser runner, engine binary, model provider and storage. Reports `ok`, `warning` or `blocked` with remediation. Never prints secrets. |
| `bugclone init --profile local-trusted` | Creates `BUGCLONE_HOME`, the artifact store, the signing key and a bootstrap token. |
| `bugclone up` / `bugclone down` | Starts or stops the pinned local Compose stack. Data is kept. |
| `bugclone gc --dry-run` | Lists expired sandboxes, volumes and artifacts owned by this installation. `gc` defaults to a dry run. |
| `bugclone profiles list` | Runtime profiles available on this host (`local_trusted`, `hardened`, `cluster`) and why others are blocked. |
| `bugclone adapters list` / `bugclone adapters validate <path>` | Installed application, data-store and device adapters, and validation of a new one. |

## Projects, sources and cases

```sh
bugclone project create --name demo
bugclone source add --repo ./demo-app --commit <sha> --project demo --upload
bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
bugclone case attach <case-id> ./evidence.png --role screenshot
bugclone case compare <case-id>
bugclone plan <case-id> --json
```

`source add --upload` packs the commit with `git archive` on your machine and uploads it as a
source snapshot (`workspace_snapshot`); use it with the Docker stack, whose API cannot read a host
checkout. Without `--upload` the API reads `--repo` itself, which only lite mode on the same machine
allows. `--subdir` names the application directory inside the repository.

Attachment roles include `screenshot`, `reference_screenshot`, `video`, `report_text`, `pdf`,
`har`, `log`, `otel_trace`, `playwright_trace`, `sentry_event`, `jaeger_trace`, `openapi`,
`schema_dump` and `reference_dataset`.

## Approvals

```sh
bugclone approval list --case <case-id>
bugclone approval review <approval-id>     # interactive; shows actor, materials, destinations, plan hash, expiry
```

`approval review` requires an interactive terminal and a human principal with `approval:decide`.

## Runs

```sh
bugclone run <case-id> --data-mode synthetic-only
bugclone status <run-id> --json
bugclone events <run-id> --follow
bugclone cancel <run-id>
bugclone report <run-id> --format json
```

`--data-mode approved-reference-reduction` uses an approved reference dataset. `case compare`
shows a case's runs side by side across revisions and runtime profiles; `experiment run` repeats a
case under controlled variations (browsers, timing, concurrency) and reports statistics separately
from the strict verdict. `events --follow`
resumes from the last received event after a reconnect. `cancel` is idempotent; the run moves to
`CANCELLING` and then `CANCELLED` once sandboxes are cleaned up.

## Capsules

```sh
bugclone export <run-id> --output bugclone-demo.bcz
bugclone capsule inspect ./bugclone-demo.bcz
bugclone replay ./bugclone-demo.bcz [--expect defect]
bugclone verify-fix ./bugclone-demo.bcz --source <approved-source-id> [--expect fix]
```

* `export` requires an `EXPORT_CAPSULE` approval and a passed privacy gate.
* `capsule inspect` validates the schema version, checksums, sizes, path safety and signature and
  prints a JSON summary without executing anything.
* `replay` asks for confirmation, prepares a clean sandbox and runs the capsule's tests and oracle;
  it needs no model provider and no reference data. A local `--source DIR` that is not the revision the
  capsule was built from is refused before any command with `SOURCE_MISMATCH` and exit code 14
  ([capsule format](capsule-format.md#inspect-replay-and-verify-a-fix)).
* `verify-fix` returns 0 only when the original failure no longer occurs on the approved revision,
  the negative control passes and no regression check fails.

## Experiments and integrations

```sh
bugclone experiment run <case-id>
bugclone experiment status <experiment-id>
bugclone experiment cancel <experiment-id>
bugclone integrations test <provider>
```

## Discovery

```sh
bugclone discover run --project demo-store --spec discovery.yaml
bugclone discover status <campaign-id>
bugclone discover findings <campaign-id>
bugclone discover coverage <campaign-id>
bugclone discover cancel <campaign-id>
bugclone discover reproduce <finding-id>
bugclone discover wait <campaign-id> --fail-on-severity high --known-findings baseline.json
```

`discover run --wait` and `discover wait` take the CI policy: `--fail-on-severity` (`low`, `medium`,
`high`, `critical`) lets only verified findings at or above that severity fail the gate, and
`--known-findings` names a baseline of accepted prior findings (a JSON list of fingerprints or a saved
`discover findings --json` page). The JSON result then carries a `policy` object with the counts the
gate used.

Discovery exit codes reuse the table above: 10 when a confirmed finding meets the configured CI
gate, 12 for inconclusive campaigns, 0 when no finding met the gate (which is **not** proof that the
application is free of defects), 13–15 for infrastructure, policy and timeout failures. See
[Autonomous discovery](discovery.md).

## MCP server

```sh
bugclone mcp serve --transport stdio
```

Starts the MCP server for a local AI client. Protocol messages use stdout; logs go to stderr. The
server acts with the scopes of the configured token, validates the project on every call and never
exposes an approval-decision tool. Example client configuration:

```json
{
  "mcpServers": {
    "bugclone": {
      "command": "bugclone",
      "args": ["mcp", "serve", "--transport", "stdio"],
      "env": { "BUGCLONE_API_URL": "http://127.0.0.1:7460" }
    }
  }
}
```

Teams use the Streamable HTTP endpoint `https://<host>/mcp` with an OIDC or service token (see the
[operator guide](operator-guide.md#mcp-over-http)). Tools: `bugclone_create_case`,
`bugclone_attach_artifact`, `bugclone_analyze_case`, `bugclone_start_run`, `bugclone_get_run`,
`bugclone_list_hypotheses`, `bugclone_get_report`, `bugclone_list_artifacts`,
`bugclone_request_capsule`, `bugclone_replay_capsule`, `bugclone_verify_fix`,
`bugclone_cancel_run`, `bugclone_list_cases`, plus capability, experiment and discovery tools.
Resources: `bugclone://cases/{id}/summary`, `bugclone://runs/{id}/report`,
`bugclone://artifacts/{id}/sanitized-preview`, `bugclone://capsules/{id}/manifest`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `BUGCLONE_HOME` | `~/.bugclone` | Local state: artifact store, database, token, signing key, sandboxes. |
| `BUGCLONE_API_URL` | `http://127.0.0.1:7460` | API used by the CLI, SDK and MCP server. |
| `BUGCLONE_TOKEN` | token file | API token for clients. Prefer the token file or keyring. |
| `BUGCLONE_DATABASE_URL` | SQLite in `BUGCLONE_HOME` | Metadata database (PostgreSQL in Compose and team mode). |
| `BUGCLONE_ARTIFACT_BACKEND` | `fs` | `fs` or `s3` (`BUGCLONE_S3_*`). |
| `BUGCLONE_WORKFLOW_BACKEND` | `local` | `local` or `temporal` (`BUGCLONE_TEMPORAL_ADDRESS`). |
| `BUGCLONE_LLM_PROVIDER` | `mock` | `mock`, `ollama`, `openai_compatible`, `openai`, `anthropic`; `BUGCLONE_LLM_BASE_URL`, `BUGCLONE_LLM_MODEL`, key via `BUGCLONE_LLM_API_KEY_REF`. |
| `BUGCLONE_RUNNER_IMAGE`, `BUGCLONE_BROWSER_IMAGE` | `bugclone/runner:dev`, `bugclone/browser-runner:dev` | Sandbox runner images. |
| `BUGCLONE_ENGINE_BIN` | discovered | Path to the `bugclone-engine` binary. |
| `BUGCLONE_TELEMETRY` | `off` | `off` or `local` (OpenTelemetry to your own collector via `OTEL_*`). |
