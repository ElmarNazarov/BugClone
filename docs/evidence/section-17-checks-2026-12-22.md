# Evidence: Master §17 release checks — coverage, capsule replay, release documents, P0/P1 (2026-12-22)

This record is an **automated agent record, pending maintainer acceptance**: the checks were run by
an automated coding agent and no human reviewed the results before this file was written. It does
not mark any requirement or release criterion accepted.

## Context

| Item | Value |
| --- | --- |
| Report date | 2026-12-22 |
| Run by | Automated coding agent (not a maintainer) |
| Code under test | `main` at `826a0e7` plus the changes of this pull request (tests, the leak-gate tar fix, the demo-script path fix, the two workflows) |
| CI host | GitHub-hosted `ubuntu-24.04` runners; runs on the temporary branch `verify/s17-checks`, deleted afterwards |
| Local host | Windows 11 Pro 10.0.26300, Python 3.12 (uv workspace venv), Docker Desktop |
| Data | Synthetic only (demo order system, warehouse-crm demo, synthetic unit-test fixtures) |
| Raw outputs | [`data/section-17-checks-2026-12-22/`](data/section-17-checks-2026-12-22/) |

## 7.1 Unit coverage of policy, oracle and state-machine code

### Definition and tools

* **Scope.** The files listed in [`scripts/dev/coverage-scope.json`](../../scripts/dev/coverage-scope.json),
  grouped as *policy*, *oracle* and *state machine*, for Python and for the Rust data engine. The
  scope file states why two candidates are left out (`discovery/state.py` holds state signatures,
  not a state machine; `apps/api/state.py` is application wiring).
* **Measure.** Line coverage of each file and of each group, from the unit suites; the floor is
  85 % line coverage for every file and every group. Branch coverage is computed and reported with
  the list of untaken branches, without a floor (Master §17 asks for a branch analysis, not a branch
  threshold). No code is excluded from measurement (no `pragma: no cover`, no llvm-cov ignores).
* **Python.** pytest 9.2.0, pytest-cov 7.1.0, coverage.py 7.18.0, `--cov-branch`, unit marker set
  `not integration and not docker and not e2e and not slow`.
* **Rust.** cargo-llvm-cov 0.9.4 on the pinned toolchain `nightly-2026-12-15` (branch coverage
  needs the unstable `-Z coverage-options=branch`), `--workspace --locked --branch`.
* **Gate.** [`scripts/dev/coverage_gate.py`](../../scripts/dev/coverage_gate.py) reads both reports
  and the scope; a listed file that is not measured fails, an unreadable report is `BLOCKED`
  (exit 2). The new [`coverage` workflow](../../.github/workflows/coverage.yml) runs it on pushes to
  `main`, on pull requests and on demand.

### Results

Two consecutive green runs of the `coverage` workflow: [51034967160](https://github.com/ElmarNazarov/BugClone/actions/runs/51034967160) and
[51037883895](https://github.com/ElmarNazarov/BugClone/actions/runs/51037883895) (all files ≥ 85 %). The numbers below are from run 51037883895
([Python gate JSON](data/section-17-checks-2026-12-22/coverage-python-gate-51037883895.json),
[Rust gate JSON](data/section-17-checks-2026-12-22/coverage-rust-gate-51037883895.json)).

**Python**

| Group | File | Lines covered | Line % | Branches covered | Branch % |
|---|---|---:|---:|---:|---:|
| **python/policy** | *group total* | 939/953 | **98.5 %** | 470/476 | 98.7 % |
| | `packages/domain/src/bugclone_domain/models/policy.py` | 86/88 | 97.7 % | 18/20 | 90.0 % |
| | `packages/capsule/src/bugclone_capsule/policy.py` | 51/51 | 100.0 % | 34/34 | 100.0 % |
| | `packages/privacy/src/bugclone_privacy/gate.py` | 225/237 | 94.9 % | 80/84 | 95.2 % |
| | `workers/runner-launcher/src/bugclone_runner/policy.py` | 577/577 | 100.0 % | 338/338 | 100.0 % |
| **python/oracle** | *group total* | 1954/2083 | **93.8 %** | 907/1012 | 89.6 % |
| | `packages/oracle/src/bugclone_oracle/__init__.py` | 8/8 | 100.0 % | 0/0 | n/a |
| | `packages/oracle/src/bugclone_oracle/compiler.py` | 46/48 | 95.8 % | 20/22 | 90.9 % |
| | `packages/oracle/src/bugclone_oracle/evaluator.py` | 148/153 | 96.7 % | 72/74 | 97.3 % |
| | `packages/oracle/src/bugclone_oracle/observations.py` | 95/100 | 95.0 % | 28/36 | 77.8 % |
| | `packages/oracle/src/bugclone_oracle/semantics.py` | 576/652 | 88.3 % | 311/368 | 84.5 % |
| | `packages/oracle/src/bugclone_oracle/signature.py` | 185/195 | 94.9 % | 98/112 | 87.5 % |
| | `packages/oracle/src/bugclone_oracle/sqlguard.py` | 263/270 | 97.4 % | 135/140 | 96.4 % |
| | `packages/oracle/src/bugclone_oracle/testing.py` | 22/22 | 100.0 % | 2/2 | 100.0 % |
| | `packages/oracle/src/bugclone_oracle/verification.py` | 120/122 | 98.4 % | 67/68 | 98.5 % |
| | `packages/oracle/src/bugclone_oracle/render/__init__.py` | 3/3 | 100.0 % | 0/0 | n/a |
| | `packages/oracle/src/bugclone_oracle/render/_embed.py` | 9/9 | 100.0 % | 2/2 | 100.0 % |
| | `packages/oracle/src/bugclone_oracle/render/_pytest_runtime.py` | 220/220 | 100.0 % | 76/76 | 100.0 % |
| | `packages/oracle/src/bugclone_oracle/render/playwright_renderer.py` | 125/134 | 93.3 % | 63/72 | 87.5 % |
| | `packages/oracle/src/bugclone_oracle/render/pytest_renderer.py` | 53/56 | 94.6 % | 16/18 | 88.9 % |
| | `workers/orchestrator/src/bugclone_orchestrator/workflow/gates.py` | 81/91 | 89.0 % | 17/22 | 77.3 % |
| **python/state_machine** | *group total* | 256/259 | **98.8 %** | 49/50 | 98.0 % |
| | `packages/domain/src/bugclone_domain/state.py` | 50/50 | 100.0 % | 20/20 | 100.0 % |
| | `workers/orchestrator/src/bugclone_orchestrator/runstate.py` | 134/134 | 100.0 % | 20/20 | 100.0 % |
| | `workers/runner-launcher/src/bugclone_runner/sandbox_state.py` | 72/75 | 96.0 % | 9/10 | 90.0 % |

**Rust** (paths under `packages/engine-rs/`)

| Group | File | Lines covered | Line % | Branches covered | Branch % |
|---|---|---:|---:|---:|---:|
| **rust/policy** | *group total* | 301/309 | **97.4 %** | 99/102 | 97.1 % |
| | `crates/protocol/src/checks.rs` | 115/115 | 100.0 % | 52/52 | 100.0 % |
| | `crates/protocol/src/deadline.rs` | 38/42 | 90.5 % | 7/8 | 87.5 % |
| | `crates/synthesis/src/privacy.rs` | 148/152 | 97.4 % | 40/42 | 95.2 % |
| **rust/oracle** | *group total* | 944/978 | **96.5 %** | 152/178 | 85.4 % |
| | `crates/constraints/src/eval.rs` | 600/611 | 98.2 % | 93/102 | 91.2 % |
| | `crates/constraints/src/validate.rs` | 280/303 | 92.4 % | 53/68 | 77.9 % |
| | `crates/synthesis/src/score.rs` | 64/64 | 100.0 % | 6/8 | 75.0 % |
| **rust/state_machine** | *group total* | 544/576 | **94.4 %** | 131/166 | 78.9 % |
| | `crates/reducer/src/lib.rs` | 411/438 | 93.8 % | 99/130 | 76.2 % |
| | `crates/reducer/src/ddmin.rs` | 133/138 | 96.4 % | 32/36 | 88.9 % |

### Before the new tests

The first CI measurement (run [51024475286](https://github.com/ElmarNazarov/BugClone/actions/runs/51024475286), and the same scope locally) was below
the floor for `privacy/gate.py` (79.7 % lines), `render/_pytest_runtime.py` (42.7 % lines; the
generated pytest runtime was only executed inside sandboxes, never in-process) and, by combined
line+branch figure, for `capsule/policy.py`, `domain/state.py`, `render/_embed.py` and
`orchestrator/runstate.py`. The first Rust measurement (run [51027851516](https://github.com/ElmarNazarov/BugClone/actions/runs/51027851516)) was below
the floor for `constraints/src/eval.rs` (80.4 %) and `synthesis/src/privacy.rs` (81.6 %), with
`protocol/src/checks.rs` at 85.2 %. New behavioural tests (each with `req` markers of existing IDs)
closed the gaps; no product code changed for coverage:

* Python: `packages/oracle/tests/test_pytest_runtime.py`, `test_embed_regions.py`,
  `packages/capsule/tests/test_policy.py`, `packages/domain/tests/test_state_machines.py`,
  `packages/privacy/tests/test_gate_edges.py`, `test_gate_tar.py`,
  `workers/orchestrator/tests/test_runstate_handle.py`,
  `workers/runner-launcher/tests/test_policy_deny_branches.py` (83 tests, one strict `xfail`, see below).
* Rust: `crates/constraints/tests/eval_semantics.rs` (20 tests), `crates/synthesis/tests/privacy.rs`
  (11), `crates/protocol/tests/checks.rs` (6).

### Branch-coverage review

Files with branch coverage below 90 % and what the untaken branches are:

* `oracle/semantics.py` (84.5 %): defensive type checks on decoded observation values (non-string
  names, non-mapping selectors, NaN/infinite numbers, over-long numeric text, malformed bracket
  patterns) and error paths for missing or failed observations. They are reached only with
  malformed observation documents, which the schema layer already rejects in the normal path.
* `oracle/observations.py` (77.8 %): out-of-range action/step indexes and tie-breaking between
  equal observation keys.
* `oracle/signature.py` (87.5 %), `render/playwright_renderer.py` (87.5 %), `render/pytest_renderer.py`
  (88.9 %): optional operations/fields absent and alternative check kinds in loops.
* `orchestrator/workflow/gates.py` (77.3 %): case or approval not found, and approval missing with
  `request_if_missing=False`.
* Rust `reducer/src/lib.rs` (76.2 %): resume-state rejection paths (state version, reference,
  schema or roots hash mismatch), column-kind specific simplification candidates (boolean, enum
  without values) and early exits when no checks are needed. `constraints/src/validate.rs` (77.9 %):
  the `loaded` data absent, NOT NULL message variants and self-referencing foreign keys.
  `synthesis/src/score.rs` (75.0 %): a candidate list with no admissible best candidate and equal
  size tie-break. `protocol/src/deadline.rs` (87.5 %): a zero deadline and an expired deadline at the
  check point.
* llvm-cov lists a branch once per generic instantiation, so the raw gap list in the Rust gate JSON
  can name a line more than once (for example `protocol/src/checks.rs` lists gap records while its
  summary is 52/52); the percentages above are llvm-cov's own summary.

None of the untaken branches is a decision path that assigns a verdict without a test; they are
recorded here for the maintainer's review.

### Finding from the new tests

* **`extra_hosts` mapping keys are not checked** (fixed in the
  [follow-up](section-17-followup-2026-12-22.md#2-extra_hosts-in-mapping-form)) by the launch policy
  (`workers/runner-launcher/src/bugclone_runner/policy.py`): `{"host.docker.internal": "10.0.0.1"}`
  is accepted while the list form `host.docker.internal:10.0.0.1` is denied as `host_gateway`. The
  `host-gateway` value itself is denied in both forms, so no route to the Docker host opens. Not
  fixed here (the file is not named by an open task, so a product change needs a task first); the
  test `test_extra_hosts_dict_key_host_docker_internal_matches_list_form` is a strict `xfail` that
  starts failing once the keys are checked. Listed in [known limitations](../known-limitations.md).

## 7.2 Capsule replay on a fresh host

### Method

The new [`capsule-replay` workflow](../../.github/workflows/capsule-replay.yml) (on demand and
weekly) has a *produce* job that runs the synthetic `demo-order-system` case on the local Docker
stack (`just demo`) and exports the run's `SOURCE_REFERENCE` capsule and a `SOURCE_INCLUDED` capsule
requested from the same run (`scripts/dev/export_capsule_variant.py`). A separate *replay* job starts
on a different, fresh runner, installs only the documented prerequisites (Docker, uv, just, Git,
`uv sync`, `just build-images`; [getting started](../getting-started.md)), does not start the API and
uses no model provider, then verifies and replays the capsules with `bugclone replay`.

### Results

Two runs on the same code: [51031032685](https://github.com/ElmarNazarov/BugClone/actions/runs/51031032685) and [51034967139](https://github.com/ElmarNazarov/BugClone/actions/runs/51034967139). Both
gave the same outcome (raw JSON per run in
[`capsule-replay-51031032685/`](data/section-17-checks-2026-12-22/capsule-replay-51031032685/) and
[`capsule-replay-51034967139/`](data/section-17-checks-2026-12-22/capsule-replay-51034967139/)):

| Check | Expected (Master §17, T-32) | Result in both runs |
| --- | --- | --- |
| Produce: demo case | `VERIFIED_REPRODUCTION` | `VERIFIED_REPRODUCTION`, 3/3 replays, negative control `PASS` |
| `capsule verify --require-signature --manifest-hash` | valid, signed | valid, signature verified |
| `SOURCE_REFERENCE` without a source | refusal before commands | exit 13, `SOURCE_REQUIRED`, blocked, no repetitions run (30 ms) |
| `SOURCE_REFERENCE` with the authorized checkout of the bugged revision | reproduction | exit 0 with `--expect defect`, `VERIFIED_REPRODUCTION`, 3/3, matches the capsule, negative control `PASS` |
| Tampered capsule (one byte of an entry changed) | refusal before commands | exit 14, `INTEGRITY_ERROR` (`CHECKSUM_MISMATCH`, `SIZE_MISMATCH`) |
| Wrong `--manifest-hash` | refusal | exit 14 |
| Unsupported profile (`--profile cluster` on a host without a cluster) | refusal before commands | exit 14, `POLICY_DENIED` in 257 ms, no repetitions run |
| Wrong revision (checkout of the fixed revision) | refusal before commands | **not refused**: the replay ran and ended `NO_REPRODUCTION` (exit 11) |
| `SOURCE_INCLUDED` export and replay | offline replay with included dependencies | **not performed**: the export was `BLOCKED` by the leak gate (see below) |

The workflow's final job "SOURCE_INCLUDED variant exported and replayed" therefore fails in both
runs; the produce and replay jobs pass. The workflow never reports a variant as replayed when it
was not.

### Problems found and what was done

1. **Every `SOURCE_INCLUDED` capsule was blocked (fixed in this pull request).** The export leak gate
   (`packages/privacy/src/bugclone_privacy/gate.py`) treated the embedded `app/source.tar.gz` as an
   "unrecognised binary format", a hard block, so no `SOURCE_INCLUDED` capsule could ever be
   exported. The gate now unpacks tar and tar.gz members and scans each one like any other file;
   links and devices, unreadable archives and archives over the size or entry budget still block
   (tests in `packages/privacy/tests/test_gate_tar.py`, written first and failing before the fix).
2. **The demo sources trip the secret detectors (open, needs a maintainer decision).** With the tar
   fix, the gate reads the demo source and blocks it on findings such as `PASSWORD` at
   `app/db.py` (an assignment `password = os.environ.get("POSTGRES_PASSWORD")`) and `HIGH_ENTROPY`
   at `compose.yaml` (an interpolation `${DEMO_DB_PASSWORD:?...}`). The same holds, measured locally
   on the bundled examples, for `demo-api`, `demo-data-only` and `warehouse-crm` (the latter 24
   findings). These are false positives on code that reads a secret from the environment, but
   narrowing a detector is a privacy-rule change (Master §20.7), so it is not done here. Until it is
   decided, the `SOURCE_INCLUDED` replay of the bundled demos on a fresh host is **not performed**.
   Follow-up: a dedicated synthetic example without such literals was exported `SOURCE_INCLUDED` and
   replayed on a fresh runner ([follow-up](section-17-followup-2026-12-22.md#3-source_included-capsule-replayed-on-a-fresh-runner)).
3. **Wrong revision is not refused before commands (open).** With `--source DIR` the source is
   checked by its lockfiles only (`source_verified: false`, limitation "snapshot hash was not
   verified"); the fixed revision has the same lockfiles, so the replay ran instead of refusing.
   Master §17 asks for a refusal before any command. Fixed in the
   [follow-up](section-17-followup-2026-12-22.md#1-wrong-source-revision-is-refused-before-any-command):
   a wrong revision is now refused with `SOURCE_MISMATCH`, exit 14.
4. **`SOURCE_INCLUDED` carries no dependency cache.** The capsule embeds source and hash-locked pins,
   not packages, so a replay on a fresh host needs `--allow-dependency-egress` or a pre-populated
   cache; the workflow passes the flag explicitly. Recorded in known limitations.
5. **Demo script paths (fixed).** `scripts/demo/run_demo.py` failed with a relative `--work-dir`
   (`git archive` ran in the demo repository) and with a `--summary-json` in a missing directory;
   both are fixed with a test in `tests/e2e/test_stack_tooling.py`.

## 7.3 Release documents

| Document | Present | Notes |
| --- | --- | --- |
| `CHANGELOG.md` | yes | Keep a Changelog layout; entries added for this pull request |
| Issue templates | yes | `.github/ISSUE_TEMPLATE/bug_report.yml`, `feature_request.yml`, `change_request.yml`, `config.yml` (blank issues off; contact links left empty until the maintainers set the canonical URLs) |
| Pull request template | yes | `.github/pull_request_template.md` |
| Known limitations | **added** | [`docs/known-limitations.md`](../known-limitations.md), linked from `README.md` and `docs/index.md` |
| `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1), `SECURITY.md`, `LICENSE` (Apache-2.0) | yes | |
| Maintainer documentation | yes | maintainer approval checklist and `AGENTS.md` (both moved to the internal specification later), `scripts/spec/README.md` |

`scripts/dev/docs_check.py` now requires `docs/known-limitations.md` and the bug-report template.

## 7.4 Open P0/P1 problems

| Source | State on 2026-12-22 |
| --- | --- |
| GitHub issues | none open |
| GitHub pull requests | #25 (Dependabot, postgres image), #28 (NFR-26 image scan) — open, not P0/P1 defects |
| `docs/specifications/decisions.md` | GAP-01 … GAP-07 resolved |
| Dependabot alerts | 2 open, both pillow GHSA-rr9w-vmjp-9cg9 (medium; no patched version upstream) |
| CodeQL alerts | 7 open: #25 `py/overly-permissive-file` (snapshot extractor chmod 0o644/0o755), #18 `py/full-ssrf` (runner-launcher egress-probe test fixture), #17 clear-text logging (`scripts/spec/review_scan.py`), #14/#13 URL redirection (demo order system), #12 weak hashing (API test), #5 missing rate limiting (demo API). They appear to be test, demo or tooling code, but dismissing an alert is a maintainer decision; none was dismissed |
| Open tasks | GOV-01/02/03/06/07, REL-03 (6 CRITICAL Debian CVEs without a fix), REL-04 (LGPL/MPL decision), GA-03 — maintainer-owned ([final task derivation](final-task-derivation-2026-12-22.md)) |

**P1-class problems found by these checks:**

* `SOURCE_INCLUDED` export blocked for every capsule (a major supported workflow broken) — **fixed**
  in this pull request (7.2, item 1).
* `SOURCE_INCLUDED` export of the bundled demos still blocked by detector findings — **open**,
  needs a maintainer decision on the detectors (7.2, item 2).
* Wrong revision not refused before commands — **open** (7.2, item 3).

So the release criterion "no open P0/P1" is **not met** as of this record.

### warehouse-crm

A fresh run of `just demo --yes --case warehouse-crm` on GitHub runners (temporary workflow on the
verification branch) ended `VERIFIED_REPRODUCTION` three times: runs [51024475364](https://github.com/ElmarNazarov/BugClone/actions/runs/51024475364),
[51031032731](https://github.com/ElmarNazarov/BugClone/actions/runs/51031032731) and [51034967173](https://github.com/ElmarNazarov/BugClone/actions/runs/51034967173). The last one
([summary](data/section-17-checks-2026-12-22/warehouse-crm-run-51034967173.json)): run `COMPLETED`,
3/3 matched replays, negative control `PASS`, minimal dataset 10 rows of 942 (`one_minimal`),
offline capsule replay `VERIFIED_REPRODUCTION` matching the capsule with negative control `PASS`,
fix `VERIFIED_ON_PATCH`, 151 s in total. (The first run's job was marked failed only because the
summary file's directory was missing — the demo-script fix above.)

## Local checks

* `scripts/spec/validate.py`: OK (warning: the Master revision is not approved).
* `scripts/dev/license_audit.py --node-modules <repo>/node_modules`: exit 1 with 163 findings
  (weak-copyleft and unresolved npm metadata, offline without `--registry-metadata`; the same
  classes as the NFR-30 record); no first-party file without an SPDX header.
* Unit suite (`python -m pytest -x`, unit markers) on the Windows host, before this record and the
  Rust and runner-policy tests existed: 3154 passed, 23 skipped, 1 failed —
  `test_repository_documentation_passes`, while `docs/known-limitations.md` linked to this not yet
  written file. After writing it, `tests/contract/test_dev_scripts.py` and
  `tests/contract/test_coverage_gate.py` pass (37 tests) and `scripts/dev/docs_check.py` reports OK.
  The full suite runs again in the pull request's CI.
