# bugclone-verify GitHub Action

Composite action that verifies a BugClone capsule (`.bcz`) in CI:

1. installs the pinned BugClone CLI into an isolated virtualenv (`bugclone-cli==<bugclone-version>`,
   an exact `install-spec`, or a hash-locked `requirements-file`);
2. verifies the capsule manifest with `bugclone capsule inspect <capsule> --json` (hashes, schema,
   path safety) and stops with the CLI's exit code if verification fails;
3. runs `bugclone replay <capsule> --json [--expect defect|fix]` or
   `bugclone verify-fix <capsule> --source <id> --json`;
4. writes a sanitized `summary.json`, a JUnit-compatible `junit.xml` and a redacted `bugclone.log`
   into `report-dir`, uploads that directory as a workflow artifact and sets step outputs;
5. fails the job only when the chosen expectation is not met (`fail-on: outcome`), so an
   operational failure is never confused with a demonstrated bug.

The CLI runs with a scrubbed environment: every variable whose name contains `TOKEN`, `SECRET`,
`PASSWORD`, `CREDENTIAL`, `KEY`-style credentials, `SESSION`, `COOKIE` or `AUTH`, plus `ACTIONS_*`
runtime credentials and `GITHUB_TOKEN`, is removed before the capsule is replayed. Inputs reach the
helper only through environment variables; no `${{ }}` expression is interpolated into a shell script.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `capsule` | (required) | Capsule path, relative to the workspace or absolute |
| `mode` | `replay` | `replay` or `verify-fix` |
| `source` | `""` | Approved BugClone source id of the patched revision (`verify-fix` only) |
| `expect` | `auto` | `defect`, `fix`, `none` or `auto` (`replay` -> `defect`, `verify-fix` -> `fix`) |
| `bugclone-version` | `1.0.0` | Exact CLI version from the package index |
| `install-spec` | `""` | Exact `name==version` requirement or local `.whl` path (no pip options) |
| `requirements-file` | `""` | Requirements file with hashes, installed with `--require-hashes --only-binary=:all:` |
| `python-version` | `3.12` | Python used for the CLI |
| `timeout-minutes` | `60` | Upper bound for the replay / verify-fix command (exit code 15 on expiry) |
| `report-dir` | `bugclone-report` | Output directory for `summary.json`, `junit.xml`, `bugclone.log` |
| `upload-artifact` | `true` | Upload `report-dir` as a workflow artifact |
| `artifact-name` | `bugclone-report` | Artifact name |
| `retention-days` | `14` | Artifact retention |
| `fail-on` | `outcome` | `outcome` fails the job when the expectation is not met; `never` only reports |

## Outputs

| Output | Meaning |
| --- | --- |
| `verdict` | BugClone verdict (`verify-fix` reports the fix verdict) or `UNKNOWN` |
| `exit-code` | CLI exit code |
| `outcome` | `ok`, `defect_reproduced`, `passed`, `inconclusive`, `infrastructure_error`, `denied`, `timeout`, `unknown` |
| `expectation-met` | `true` / `false` |
| `report-path` | Path of `summary.json` |
| `junit-path` | Path of `junit.xml` |

## Exit codes and expectations

| CLI exit code | Outcome | `expect: defect` | `expect: fix` | `expect: none` |
| --- | --- | --- | --- | --- |
| 0 | `ok` (the CLI applied `--expect` itself) | met | met | met |
| 10 | `defect_reproduced` | met | not met | met |
| 11 | `passed` (old failure absent) | not met | met (`replay`) | met |
| 12 | `inconclusive` (different / flaky) | not met | not met | not met |
| 13 | `infrastructure_error` | JUnit `error` | JUnit `error` | JUnit `error` |
| 14 | `denied` (policy) | JUnit `error` | JUnit `error` | JUnit `error` |
| 15 | `timeout` | JUnit `error` | JUnit `error` | JUnit `error` |

`verify-fix` with `expect: fix` is met only on exit code 0 (the CLI returns 0 only for a verified fix).
Infrastructure, denial and timeout are reported as JUnit `<error>`, a missed expectation as `<failure>`.

## Example: replay a capsule on pull requests (untrusted code, no secrets)

Pin every action to a full commit SHA (replace `OWNER/bugclone@<commit-sha>` with the repository and
the reviewed commit you trust). Pull requests from forks get a read-only token and no secrets with
the `pull_request` trigger; never use `pull_request_target` for this workflow.

```yaml
name: bugclone-capsule
on:
  pull_request:
    paths: ["capsules/**", "src/**"]
permissions:
  contents: read
jobs:
  replay:
    runs-on: ubuntu-24.04
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - id: bugclone
        uses: OWNER/bugclone/integrations/github-action@<commit-sha>
        with:
          capsule: capsules/checkout-overshipment.bcz
          mode: replay
          expect: defect
          bugclone-version: "1.0.0"
      - name: Show verdict
        if: always()
        env:
          VERDICT: ${{ steps.bugclone.outputs.verdict }}
          EXIT_CODE: ${{ steps.bugclone.outputs.exit-code }}
        run: echo "BugClone verdict $VERDICT (exit code $EXIT_CODE)"
```

## Example: verify a fix on the default branch

```yaml
name: bugclone-verify-fix
on:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  verify-fix:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: OWNER/bugclone/integrations/github-action@<commit-sha>
        with:
          capsule: capsules/checkout-overshipment.bcz
          mode: verify-fix
          source: src_0190f5a27c3d7e4f
          requirements-file: ci/bugclone-requirements.txt
          artifact-name: bugclone-verify-fix
```

## Runner requirements and limitations

* Replay prepares a clean sandbox through the BugClone CLI, which needs a Linux runner with Docker
  (GitHub-hosted `ubuntu-24.04` qualifies). Without Docker the CLI returns exit code 13 with a
  remediation message; the action reports it as an infrastructure error, not as a bug verdict.
* Use a dedicated or self-hosted runner class for private code, as documented for your trust class.
* The action never publishes to issues or pull requests: publishing goes through BugClone's
  approval-gated publisher (`bugclone_integrations.Publisher`), which needs a separate human approval.
* `summary.json` contains only redacted CLI JSON (`inspect`, `result`); the redaction here is a
  conservative pattern filter on top of the CLI's own sanitization, not a replacement for it.
* The action is verified by unit tests with a fake CLI (`adapters/integrations/tests/test_github_action.py`);
  it has not been exercised on a live GitHub runner yet.
