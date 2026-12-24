# External validation: clean-host install and real-world runs (2026-12-24)

> **Automated agent record, pending maintainer acceptance.** Written by an automated coding agent acting
> as an external user, on the maintainer's own other projects and on clean GitHub-hosted runners, as the
> maintainer decided for GA steps 8.3 and 8.4. Nothing here marks a requirement accepted.

| Field | Value |
|---|---|
| Who | An automated agent (Claude Code), not a person; it used only the public documentation, CLI and REST API |
| Where | Clean GitHub-hosted runners, `ubuntu-latest` (image `ubuntu26 20261214.36.1`, 4 CPU threads, 15 GiB RAM, about 86 GB free disk), Docker 29.4.2, Compose v5.1.3, Git 2.56.1, uv 0.14.0 (official installer), just 1.45.0 (apt) |
| What | [fresh-install](../../.github/workflows/fresh-install.yml) and [external-validation](../../.github/workflows/external-validation.yml) on branch `feat/external-validation` (pull request #72) |
| Projects | [RolloutLab](https://github.com/ElmarNazarov/RolloutLab) at `67d5e2aa` (first run at `179ea4a8`, before RolloutLab's history was rewritten the same day) (`examples/warehouse`, FastAPI + PostgreSQL; `examples/warehouse-go`, Go net/http + PostgreSQL) and [ContractLens](https://github.com/ElmarNazarov/ContractLens) at `40903257` (`examples/odata-mock` gateway, Python stdlib, no database); both public repositories of the maintainer, cloned read only. StateForensics was inspected and not used: it has no small HTTP service with a database |
| Procedure | [External validation](../operations/external-validation.md); cases in [scripts/external-validation](../../scripts/external-validation/README.md) |
| Not done | A discovery campaign (see [below](#discovery-campaign-not-attempted)); a validation by a person outside the project |

## 1. Clean-host install from the public documentation

The runner started without uv, just, a BugClone checkout or `~/.bugclone`. The workflow copies the commands
of README and Getting started literally (prerequisites, `git clone https://github.com/ElmarNazarov/BugClone.git`,
`uv sync --all-packages`, `just build-images`, `just up`, `uv run bugclone doctor`, `just demo --yes`, the
SOURCE_INCLUDED replay of [examples/sample-capsules](../../examples/sample-capsules/README.md), `just down --volumes`).

| Run | Revision | Result |
|---|---|---|
| [51585698275](https://github.com/ElmarNazarov/BugClone/actions/runs/51585698275) | `d837d93f` (first docs fixes) | every step exit 0; build-images 232 s, up 23 s, demo 86 s, replay 18 s; demo `VERIFIED_REPRODUCTION` 3/3 with negative control `PASS`, minimal dataset 4 of 1,054 rows, capsule 30,767 bytes with verified signature, offline replay `VERIFIED_REPRODUCTION`, fix `VERIFIED_ON_PATCH`; sample capsule replay `VERIFIED_REPRODUCTION` with negative control `PASS`; no container left |

Final run on the final documentation: see [section 4](#4-final-runs).

## 2. Real-world runs on the maintainer's projects

For each case `validate_case.sh` cloned the project at the pinned commit and committed on a throwaway local
branch (never pushed): the onboarding (`bugclone.app.yaml`, for ContractLens also a `Dockerfile` and a
one-line change to bind to all interfaces), a synthetic defect marked `BUGCLONE-EXTERNAL-VALIDATION`, and its
revert as the fix. Then only public commands: `project create`, `source add` (first as documented, then with
`--upload`), `case create`, `case attach`, `plan analyze`, `plan submit` (human-written plan), `run start`,
`status`, `report`, `run datasets`, `run oracle-results`, `events`, `export`, `capsule download`,
`capsule signing-key`, `capsule inspect`, `capsule verify`, `replay` (local, from a checkout of the bugged
commit) and `verify-fix`. Each approval (`LAUNCH_PLAN`, `ENABLE_DEPENDENCY_EGRESS`, `EXPORT_CAPSULE`) was printed
with its scope and decided with the operator token (`POST /approvals/{id}/decide`).

| Case | Synthetic defect | Expect |
|---|---|---|
| `rolloutlab-warehouse-fastapi` | `GET /orders/{id}` calls `.lower()` on a legacy NULL status: HTTP 500 | verified |
| `rolloutlab-warehouse-go` | `GET /orders/{id}` scans a NULL status into a Go `string`: HTTP 500 "read failed" | verified |
| `contractlens-odata-gateway` | the portal sandbox's `maxLength` check is off by one: an 11-character invoice number gets 422 | not-verified (no database) |

First run, [51587774118](https://github.com/ElmarNazarov/BugClone/actions/runs/51587774118) (revision `c92752e7`, RolloutLab at `179ea4a8`):

| Case | Run verdict | Verification | Minimal dataset | Stopped at |
|---|---|---|---|---|
| rolloutlab-warehouse-fastapi | `VERIFIED_REPRODUCTION` (run `01a2a81e-48de…`) | 3/3 `MATCHED_FAILURE`, negative control `PASS` | 1 synthetic row, `one_minimal` | export: problem 4 below |
| rolloutlab-warehouse-go | `VERIFIED_REPRODUCTION` (run `01a2a81d-bfcc…`) | 3/3 `MATCHED_FAILURE`, negative control `PASS` | 1 synthetic row, `one_minimal` | export: problem 4 below |
| contractlens-odata-gateway | `CANDIDATE` (run `01a2a81c-8bc9…`) | 3/3 `MATCHED_FAILURE`, negative control `NOT_RUN`: "negative control not generated: no trigger predicates or dataset schema" | none (no database) | expected outcome; problem 5 |

In all three cases the deterministic analysis proposed no plan (`NEEDS_INPUT`): the `--expected` text was not a
checkable predicate, and for the RolloutLab cases the plain-text report was flagged as conflicting with the
reported HTTP 500 (no `ERROR` record). The human-written plan was used; this is recorded as problem 6.

## 3. Problems found and what was done

| # | Problem | Kind | Handling |
|---|---|---|---|
| 1 | README, Getting started and the Russian quickstart said there is no public repository address (`<repository-url>`) and gave no concrete Linux commands for uv and just | docs | fixed: public clone URL, installer and apt commands |
| 2 | README's quick start began with `just setup`, which also runs `pnpm install` although pnpm is documented as needed only for Web UI work | docs | fixed: `uv sync --all-packages` as in Getting started |
| 3 | `bugclone source add --repo` as documented fails against the Docker stack: the API runs in a container, cannot read a host checkout and sees a non-loopback client, so it answers `POLICY_DENIED` with the misleading hint "your token lacks the required project role or scope" (observed in every case of run 51587774118) | product + docs | fixed test first: `source add --upload` packs the commit with `git archive`, uploads it as a source snapshot and registers a `workspace_snapshot` with commit and subdir; the denial now suggests `--upload`; docs use it (`apps/cli/tests/test_cli_core.py`) |
| 4 | A non-interactive `bugclone export` stops at the export approval; following its hint (approve, run export again) requested a new capsule with a new approval every time, so the capsule could never be fetched | product + docs | fixed test first: the hint names `bugclone capsule download <capsule-id>` for the capsule that waits (`apps/cli/tests/test_cli_runs.py`); Getting started explains it |
| 5 | A service without a database cannot reach `VERIFIED_REPRODUCTION` from an HTTP-only plan: no dataset negative control can be generated | limitation | recorded in [Known limitations](../known-limitations.md#reproduction-and-verification); the case expects `not-verified` and fails on a `VERIFIED` |
| 6a | RolloutLab's history was rewritten during the validation (its internal specification left the public repository); run [51593719554](https://github.com/ElmarNazarov/BugClone/actions/runs/51593719554) could not check out the old pin `179ea4a8` | environment | repinned to `67d5e2aa`; both defects and the onboarding apply unchanged |
| 6 | No public guide for onboarding your own application (`bugclone.app.yaml`, test plan); the planner needs a predicate-shaped `--expected`; a service bound to 127.0.0.1 or without a Dockerfile needs a change | docs + limitation | [Getting started §7](../getting-started.md#7-your-own-application) and Known limitations |

## Discovery campaign (not attempted)

A discovery campaign was not run. The planted defects are triggered by legacy rows with a NULL status that no
API call can create (`POST /orders` always writes `new`), so exploration through the REST contract could not
reach them, and writing approved invariants and a discovery spec for a different, action-triggered defect did
not fit the time available. This remains open.

## 4. Final runs

On the final revision of pull request #72 (branch head `af860cea`, tested as the merge commit `ed49c97e`):

| Workflow | Run | Result |
|---|---|---|
| fresh-install | [51599438404](https://github.com/ElmarNazarov/BugClone/actions/runs/51599438404) | success; the same steps as in section 1, all exit 0 (an earlier run on `8f5ac30f`, [51593719563](https://github.com/ElmarNazarov/BugClone/actions/runs/51593719563), took build-images 292 s, up 25 s, demo 122 s: `VERIFIED_REPRODUCTION` 3/3, negative control `PASS`, 4 of 1,054 rows, capsule 30,775 bytes with verified signature, offline replay `VERIFIED_REPRODUCTION`, fix `VERIFIED_ON_PATCH`; sample capsule replay `VERIFIED_REPRODUCTION`; no container left) |
| external-validation | [51599438360](https://github.com/ElmarNazarov/BugClone/actions/runs/51599438360) | success, all three cases met their expectation |

| Case | Reproduction | Capsule | Offline replay | Fix verification |
|---|---|---|---|---|
| rolloutlab-warehouse-fastapi | `VERIFIED_REPRODUCTION` (run `01a2a85e-6b79…`): 3/3 `MATCHED_FAILURE`, negative control `PASS`, 1 synthetic row (`one_minimal`) | 29,569 bytes, `capsule verify --require-signature` valid, signature verified | `VERIFIED_REPRODUCTION`, matches the capsule, negative control `PASS` (12.0 s) | `VERIFIED_ON_PATCH` (run `01a2a85f-ec1c…`): 3/3 pass on the fix, negative control `PASS`, the baseline still fails |
| rolloutlab-warehouse-go | `VERIFIED_REPRODUCTION` (run `01a2a85f-8fe1…`): 3/3 `MATCHED_FAILURE`, negative control `PASS`, 1 synthetic row (`one_minimal`) | 29,460 bytes, valid, signature verified | `VERIFIED_REPRODUCTION`, matches the capsule, negative control `PASS` (12.8 s) | `VERIFIED_ON_PATCH` (run `01a2a861-4772…`): 3/3 pass on the fix, negative control `PASS`, the baseline still fails |
| contractlens-odata-gateway | `CANDIDATE` (run `01a2a85d-2096…`): 3/3 `MATCHED_FAILURE`, negative control `NOT_RUN` (problem 5) | not exported: the gate refuses an unverified run | n/a | n/a |

In every case the documented `source add --repo` was still refused first (exit 14, now with the `--upload` hint) and
`--upload` registered the commit; the export stopped at its approval (exit 14) and `capsule download` fetched the
approved capsule (problem 4). Raw outputs (every command's JSON and stderr, approvals with their scopes, the capsules
and public keys) are in the run artifacts; the operator token never left the runner.

Local Docker was not used for any of this: the workstation's data disk was full and its Docker host is shared, so
every install and run happened on fresh GitHub-hosted runners. Product code changes were tested locally with
`python -m pytest apps/cli/tests` (Windows host) and by CI.
