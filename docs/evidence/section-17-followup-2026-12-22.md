# Evidence: Master §17 follow-up — wrong revision, `extra_hosts` mapping, `SOURCE_INCLUDED` replay (2026-12-22)

This record is an **automated agent record, pending maintainer acceptance**: the checks were run by
an automated coding agent and no human reviewed the results before this file was written. It does
not mark any requirement or release criterion accepted.

It follows up the three open problems of [section 17 checks](section-17-checks-2026-12-22.md).

## Context

| Item | Value |
| --- | --- |
| Report date | 2026-12-22 |
| Run by | Automated coding agent (not a maintainer) |
| Code under test | `main` at `f761872` plus the changes of this pull request |
| CI host | GitHub-hosted `ubuntu-24.04` runners; runs on the temporary branch `verify/s17-open-problems` (push trigger added there only), deleted afterwards |
| Local host | Windows 11 Pro 10.0.26300, Python 3.12 (uv workspace venv) |
| Data | Synthetic only (demo order system, `demo-source-included`, synthetic unit-test fixtures) |
| Raw outputs | [`data/section-17-followup-2026-12-22/`](data/section-17-followup-2026-12-22/) |

## 1. Wrong source revision is refused before any command

**Change.** A local replay given `--source DIR` checks the directory before anything runs
(`workers/orchestrator/src/bugclone_orchestrator/source_check.py`):

* a git working tree (DIR is the top of a repository): `HEAD` must be the manifest commit and every
  tracked file must hold that commit's content (git is asked only for `rev-parse` and `ls-tree`);
* a plain directory: its content digest must equal `content_sha256`, which new capsules record in
  `app/source.lock.json` (SHA-256 over path and content hash of each regular file of the snapshot,
  CRLF read as LF, without links, `.git/`, `.bugclone/`, `__pycache__/` and secret-like paths).

A mismatch ends `POLICY_DENIED`, `error_code: SOURCE_MISMATCH`, exit code 14, and no sandbox starts.
The specification names no error code for this refusal; 14 (`DENIED`) is the code of the other
refusals before execution (tampered capsule, unsupported profile) and is recorded as a clarification
in [`specs/007-capsule-replay/spec.md`](../../specs/007-capsule-replay/spec.md).

**Tests (written first, failing before the change).**
`workers/orchestrator/tests/test_replay.py::test_replay_refuses_a_different_source_revision_before_any_command`
(fixed revision as a `git archive` directory and as a git checkout, and the recorded commit with a
modified tracked file: all `SOURCE_MISMATCH`, exit 14, nothing provisioned; the exact revision in
both forms: `VERIFIED_REPRODUCTION`, `source_verified: true`), and
`workers/orchestrator/tests/test_source_check.py` (5 tests). Two existing tests in
`test_portable_replay.py` were adjusted: the clean-home replay now reports the plain directory as
verified, and the changed-lockfile case is refused as `SOURCE_MISMATCH`; the lockfile prerequisite
check is still exercised for a directory that cannot be checked by content.

**CI.** The `capsule-replay` workflow now asserts the refusal (step "Wrong source revision is refused
before any command"):

| Check | Run [51049543960](https://github.com/ElmarNazarov/BugClone/actions/runs/51049543960) | Run [51051869699](https://github.com/ElmarNazarov/BugClone/actions/runs/51051869699) |
| --- | --- | --- |
| `SOURCE_REFERENCE`, fixed revision as `git archive` directory | exit 14, `SOURCE_MISMATCH`, 0 repetitions, 34 ms | exit 14, `SOURCE_MISMATCH`, 0 repetitions, 47 ms |
| `SOURCE_REFERENCE`, fixed revision as git checkout | exit 14, `SOURCE_MISMATCH` ("checkout is at commit 6347c6ec845b, the capsule was built from commit eaf569c129ff"), 37 ms | same, 50 ms |
| `SOURCE_INCLUDED` capsule given its fixed revision as `--source` | exit 14, `SOURCE_MISMATCH`, 35 ms | exit 14, `SOURCE_MISMATCH`, 48 ms |
| `SOURCE_REFERENCE`, exact (bugged) revision as `git archive` directory | exit 0 with `--expect defect`, `VERIFIED_REPRODUCTION`, `source_verified: true`, 3/3, negative control `PASS` | same |

**Remaining limit.** Capsules exported before this change carry no `content_sha256`; a plain
directory given for them stays `source_verified: false` with the lockfile-only check (listed in
[known limitations](../known-limitations.md)).

## 2. `extra_hosts` in mapping form

The launch policy (`workers/runner-launcher/src/bugclone_runner/policy.py`) now checks each mapping
entry of `extra_hosts` as the list entry `key:value`, so `{"host.docker.internal": "10.0.0.1"}` is
denied as `host_gateway` like `host.docker.internal:10.0.0.1`. The strict `xfail` test
`workers/runner-launcher/tests/test_policy_deny_branches.py::test_extra_hosts_dict_key_host_docker_internal_matches_list_form`
is now a normal test (it failed before the change and passes after it, also for a mixed-case key);
`workers/runner-launcher` unit tests: 183 passed in the policy files.

## 3. `SOURCE_INCLUDED` capsule replayed on a fresh runner

**Why the bundled demos stay blocked.** Their sources still trip the export leak gate: measured
locally on the example directories, `demo-order-system` has a `PASSWORD` finding (`app/db.py`) and
a `HIGH_ENTROPY` finding (`compose.yaml`); `demo-api` and `demo-data-only` likewise (plus field
findings in `demo-api/package-lock.json`). In both CI runs the order demo's `SOURCE_INCLUDED` export
again ended "export gate BLOCKED" (recorded, not asserted). The detectors were **not** changed:
narrowing them is a privacy-rule change and a maintainer decision (Master §20.7).

**What was added.** [`examples/demo-source-included`](../../examples/demo-source-included/README.md)
is the data-only demo (same synthetic data, defect, fix and oracle) whose source holds no
secret-like literals: the report tool reads the launcher-derived `DATABASE_URL` and the example has
no `compose.yaml`. Its product source archive passes the gate (`PASSED`, no findings; test
`tests/e2e/test_source_included_example.py`). It is a `just demo` case.

**CI.** A new `produce-included` job runs the case on the local Docker stack and exports its
`SOURCE_INCLUDED` capsule through the product (`scripts/dev/export_capsule_variant.py`); the
`replay` job, on a different fresh runner with only the documented prerequisites, replays it:

| Check | Run [51049543960](https://github.com/ElmarNazarov/BugClone/actions/runs/51049543960) | Run [51051869699](https://github.com/ElmarNazarov/BugClone/actions/runs/51051869699) |
| --- | --- | --- |
| Produce: demo case | `VERIFIED_REPRODUCTION`, 3/3, negative control `PASS` | same |
| `SOURCE_INCLUDED` export | exported, 73 849 bytes, signed | exported, 73 842 bytes, signed |
| `capsule verify --require-signature --manifest-hash` | valid, signature verified | valid, signature verified |
| Replay from the capsule's own source | exit 0 with `--expect defect`, `VERIFIED_REPRODUCTION`, matches the capsule, `source: capsule-source-archive`, `source_verified: true`, 3 repetitions, negative control `PASS` (25.0 s) | same (26.3 s) |
| Fixed revision as `--source` (negative check of the source) | refused, exit 14, `SOURCE_MISMATCH` | same |

The image build of the replay used `--allow-dependency-egress`: the capsule pins hash-locked
dependencies but carries no dependency cache (unchanged limitation). The other checks of the
workflow (no source, tampered capsule, wrong manifest hash, unsupported profile) gave the same results
as in the earlier record in both runs.

**First attempt.** The first run on the branch, [51048092953](https://github.com/ElmarNazarov/BugClone/actions/runs/51048092953), failed in `produce-included`: the
capsule download asked for an `EXPORT_CAPSULE` approval that the export script did not handle. The
script now reviews an approval named by the download (only with `--yes`) and retries
(`tests/e2e/test_export_capsule_variant.py`); runs 51049543960 and 51051869699 are on that code.

## Local checks

| Check | Result |
| --- | --- |
| `pytest` unit marker set on `workers/orchestrator`, `apps/cli`, `packages/capsule`, `workers/runner-launcher` and the e2e tooling tests (`test_stack_tooling.py`, `test_source_included_example.py`, `test_export_capsule_variant.py`) | 820 passed, 6 skipped (host: engine binary, POSIX bits, symlinks) |
| `pytest` `benchmarks/runner` replay tests, `apps/api` capsule deletion, `packages/privacy` | 188 passed |
| `scripts/spec/validate.py` | OK (warning: Master revision not approved) |
| `scripts/dev/docs_check.py` | OK |
| `scripts/spec/license_audit.py --registry-metadata` | exit 0 |
| `scripts/spec/analyze.py --write` (saved results plus `s17f-unit.xml` and `s17f-setup.xml` of these tests) | RUNTIME-08, CAPSULE-05 and CAPSULE-06 derived `done`; `analyze.md` of features 004 and 007 rewritten; saved results in [data/section-17-followup-results-2026-12-22.json](data/section-17-followup-results-2026-12-22.json). `s17f-unit.xml` holds one failure, `adapters/apps/tests/test_setup_demo_repos.py::test_creates_bugged_and_fixed_commits` (its demo list lacked the new example); fixed and passing in `s17f-setup.xml` |
