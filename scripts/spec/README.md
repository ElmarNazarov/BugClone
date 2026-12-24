# scripts/spec — Spec-Driven Development guard

Pure-Python (stdlib + PyYAML + jsonschema from the dev group), cross-platform tooling that
implements the automation commands of Master spec §20.6. Run them through `uv run python` (the
`just spec-*` recipes do exactly that).

| Command | Script | What it enforces |
|---|---|---|
| `just spec-check` | `validate.py` | SDD artifacts exist; revision manifest digest matches the Master; `specs/requirements.yaml` lists **every** ID of the Master (extracted programmatically, ranges such as `FR-10–17` expanded), IDs unique, English titles, valid scope/verification/status, sections match the Master; `specs/traceability.yaml` maps 100% of IDs to existing feature specs, repository-map code paths and test selectors that exist on disk; feature specs have front matter, required sections, valid IDs, well-formed tasks and no orphan requirements |
| `just spec-trace` | `check_traceability.py` | collects IDs from `@pytest.mark.req(...)` (AST scan of every test file), Rust `// req: ID` comments and `[ID]` in TypeScript test titles; prints coverage per kind; fails on unknown/malformed IDs |
| `just spec-release-check` | `check_traceability.py --release [--scope core\|full]` | fails when an in-scope requirement verified by tests has no test (directly or through its acceptance groups), when a requirement verified by review/benchmark/drill has no passing evidence accepted by a maintainer, when a requirement is `blocked`/`stale`, when the Master revision is not approved (or, with the internal checkout, its text no longer has the approved digest), or when a decision or ADR is not confirmed by the maintainer |
| `just spec-contract-check` | `check_contract_drift.py` | regenerates JSON Schemas from `bugclone_domain` in check mode (`python -m bugclone_domain.schemas --out schemas --check`, equivalent to `bugclone-export-schemas`), reports orphan schema files, validates example documents (`examples/**/oracle.yaml`, sample capsule manifests, discovery specs, invariants, evidence bundles, and the benchmark oracles and invariant lists under `benchmarks/suites`) with the domain model and the exported schema |

All scripts accept `--json` for machine-readable output and `--root` to run against another tree.
Exit status is `0` on success and `1` on any error.

## Internal specification (public and maintainer mode)

The Master specification, the decision register, the Constitution, the spec templates and the agent
rules are internal and not part of this repository. The scripts read them from a separate checkout
that keeps their relative paths (`docs/specifications/technical-specification.md`,
`docs/specifications/decisions.md`, `.specify/...`, `AGENTS.md`): `$BUGCLONE_INTERNAL_DIR` (absolute,
or relative to the repository root), otherwise `<repo>/internal` (git-ignored).

* **Internal checkout present** (maintainers): every check runs, including the Master checks.
* **Internal checkout absent** (public CI, outside contributors): the checks that need its text print
  a `SKIPPED: <check>: internal specification not available ...` line (and list it under `skipped`
  in `--json` output); they never count as passed. Everything else runs unchanged and must pass.

| Script | Skipped without the internal checkout |
|---|---|
| `validate.py` | Master digest against the revision manifest; Master IDs and sections against `requirements.yaml`; presence of the internal artifacts |
| `check_traceability.py --release` | Master digest against the approved manifest; decision register against the confirmation record |
| `review_scan.py` (`workflow`) | agent rules, decision ids, commits that touched the Master |
| `maintainer.py approve-revision`, `confirm-decisions` | refuse to run (they need the internal text) |

The maintainer's approvals that the release gate needs stay public in `specs/`:
`specs/revision-manifest.json` (Master revision, commit, normalized SHA-256 and its approval) and
`specs/decision-confirmations.json` (every confirmation of the decision register and the ADRs, with the
change-log row it copies). `check_traceability.py --release` therefore knows without the Master text
whether the revision is approved and whether every public ADR is confirmed.

## Evidence (SDD-11)

Requirements verified by benchmark, measurement, drill, review, inspection or demo carry evidence
items in `specs/requirements.yaml`:

```yaml
    evidence:
      - {kind: "inspection", ref: "docs/evidence/evidence-cve-scan.md", sha256: "<LF-normalised sha256>",
         recorded: "2026-12-20", result: "fail", by: "automated agent", accepted: false, note: "..."}
```

`uv run python scripts/spec/record_evidence.py --id ID --kind KIND --ref FILE --result pass|fail|partial|blocked [--note ...] [--replace]`
writes such an item (digest and date computed, `accepted: false`, the requirement's status
untouched). `validate.py` checks the fields, that a repository `ref` exists and still has the
recorded digest (an edited evidence file must be re-recorded), and rejects `accepted: true` unless
`by` names a maintainer (`maintainer:<name>`): an automated agent never accepts its own evidence.
`check_traceability.py` reports such requirements as `evidence_pending` until an item with
`result: pass` is accepted by a maintainer (`evidence_accepted`); `--release` lists pending
evidence as a gap.

## Maintainer decisions (SDD-01, SDD-09, SDD-11)

`scripts/spec/maintainer.py` records the decisions only the maintainer takes; automated agents never run
it. The maintainer's approval checklist is part of the internal specification.

| Command | What it records |
|---|---|
| `pending` | Lists evidence with result `pass` that waits for acceptance, with the command for each. |
| `approve-revision --maintainer <name>` | Refuses if the Master differs from the manifest digest; otherwise sets `approved`, `approved_by: maintainer:<name>`, `approved_at` in `specs/revision-manifest.json`, stores the Constitution digest and writes the maintainer's SDD-01 evidence. |
| `accept --maintainer <name> --id ID --ref FILE [--note ...]` | Adds a maintainer item next to the agent's item. Only `pass` evidence whose file still has the recorded digest is accepted; partial or failed evidence is fixed and recorded again. |
| `confirm-decisions --maintainer <name>` | Appends the confirmation of every `DEC-*` decision and every ADR to the change log of the internal decision register and copies it to `specs/decision-confirmations.json`. |

## Workflow guard (SDD-03, SDD-05, SDD-12)

`workflow_guard.py --base <target> [--head HEAD]` checks the commits of a pull request (merges
skipped) that change production source (files under `src/` or `crates/`, tests excluded). It runs in
the `spec` job of `ci.yml` on every pull request and locally as `just spec-workflow`.

| Rule | Fails when |
|---|---|
| conventional-commits | the subject has no Conventional Commits type |
| SDD-05 | a `feat`/`fix`/`perf` commit has no test change in the same or an earlier commit of the range (a test added after the implementation is not test-first) |
| SDD-12 | a `fix` has no changed test file with a requirement marker before or with it, and no `Regression-Test: <path>` trailer naming an existing marked test |
| SDD-03 | a changed source file is named by no task's `Files:`, only by `blocked` tasks, or only by features that are blocked or lack a consistent `analyze.md` |

A `TDD-Exempt: <reason>` trailer documents an allowed exception (throwaway spike, non-behavioural
change); it lifts SDD-05 and SDD-12 for that commit and is listed in the report. `--units` replays the
rule over history: each merge on the first-parent line as its pull request, each direct commit on its
own. The guard cannot show that a test failed before the implementation; it shows the order.

## Convergence report (SDD-10)

`convergence.py --results <junit.xml|saved.json> [--results-ref DOC] [--out REPORT.md]` lists every claim
of the repository (tasks recorded `done`, features and requirements in `implemented`, `verified` or
`accepted`) with the passing test or recorded evidence that supports it, using the derivation of
`analyze.py`. Exit status 1 when a claim is unsupported or no results are given. It is an input to the
independent review of SDD-10, not that review.

## Analyze records (SDD-03, SDD-10)

`analyze.py` is the automated *analyze* step of Master §20.3: a cross-artifact consistency check of
every feature's `spec.md`, `plan.md`, `tasks.md` and `specs/traceability.yaml`, written to
`specs/NNN-*/analyze.md`.

```sh
uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration" \
    --junitxml <scratch>/junit.xml
uv run python scripts/spec/analyze.py --results <scratch>/junit.xml \
    --save-results docs/evidence/data/<name>.json --results-ref docs/evidence/<record>.md \
    --update-tasks --write
uv run python scripts/spec/analyze.py --check    # analyze.md present and current; no done task without evidence
```

| Check | Severity |
|---|---|
| spec front matter IDs = IDs the trace maps to the feature | error |
| declared requirements stated in `## Requirements`; acceptance IDs referenced in the spec | warning |
| every declared ID covered by a task; task dependencies resolve | error |
| task IDs declared by the spec; task files exist | warning |
| the plan's `Test selectors (traceability)` line = the trace selectors of the feature; the selectors exist | warning / error |
| checked plan items with an automated criterion hold (task coverage, acceptance mapping) | error |
| a task recorded `done` has an `- **Evidence:**` line and, with `--results`, a passing test in its files (or passing recorded evidence) for every ID it lists | error |

Task states are derived from evidence, never from file presence: `done` needs, for every listed ID,
a test inside the task's files that **passed** in the given JUnit report (or a recorded evidence item
with result `pass`); `in_progress` means some file of the task exists; `planned` means none does.
`--update-tasks` writes the derived state and an `- **Evidence:**` line under every task. Rust and
TypeScript tests count only when their results are given in the same JUnit format. `--check` compares
a digest of the inputs (spec, plan, tasks, the feature's trace entries) with the one recorded in each
`analyze.md`; changing any of them requires re-running the analysis.

The records were produced after implementation had started; they do not show that the analyze step
preceded production code (SDD-03), and they are script output, not the independent review SDD-10
asks for.

## Licence audit (NFR-30)

`uv run python scripts/spec/license_audit.py [--registry-metadata] [--json F] [--markdown F] [--notices F] [--strict]`
inventories every locked third-party package of `uv.lock`, `pnpm-lock.yaml` and
`packages/engine-rs/Cargo.lock`, resolves the declared licence from local metadata (installed
distributions and the uv cache, `node_modules/.pnpm/*/package.json`, the Cargo registry sources or
`.crate` archives), classifies the SPDX expression (`permissive`, `weak-copyleft`, `strong-copyleft`,
`unknown`) and the scope (`runtime` when reachable from non-dev dependencies of first-party
packages, else `dev`), and checks the first-party policy of ADR 0014 (every manifest declares
`Apache-2.0`, `LICENSE` is the Apache-2.0 text, `NOTICE` exists, no foreign
`SPDX-License-Identifier` header in tracked sources). Exit `0` when no runtime package is
strong-copyleft, unknown or unresolved and the first-party policy holds, `1` otherwise, `2` when a
lockfile is missing. Platform-specific packages that are not installed on the host stay
`unresolved` unless `--registry-metadata` allows read-only lookups in the PyPI, npm and crates.io
JSON APIs (the only hosts the script contacts); the source of every licence is recorded.

Decisions:

* LGPL/EPL runtime packages are reported as `weak-copyleft-review` (ADR 0014 names only MPL-2.0 as
  allowed unmodified) but fail the run only with `--strict`; GPL/AGPL/SSPL in runtime scope always fail.
* `OR` takes the most permissive alternative, `AND` the most restrictive, `WITH` exceptions keep the
  base licence; a bare `BSD`/`BSD License` classifier is recorded as `BSD-like` (permissive).
* Per-file SPDX headers are optional (ADR 0014 "may carry"); only a header naming a licence other
  than `Apache-2.0` is a finding.

## Vulnerability scan (NFR-26)

`uv run python scripts/spec/cve_scan.py --out DIR [--only python,js,rust] [--markdown F]` scans the
three lockfiles: Python with `pip-audit` (pinned, isolated `uv run --with`, OSV service) on a
marker-free `uv export --frozen` of every package, extra and group; JavaScript with
`pnpm audit --json`; Rust with `cargo audit --json` built and run in a throwaway
`bctest-cargo-audit-*` container of the pinned Rust image (lockfile mounted read-only). Severities
come from the GitHub advisory rating of the advisory or its `GHSA-*` alias in OSV, else from the
CVSS 3.x base score of its vector, else `UNRATED`; aliases are counted once; every advisory carries
the runtime/dev scope of `license_audit.py`. Raw scanner outputs and `cve-scan-summary.json` are
written to `DIR`. Exit `0` when every scanner ran and no runtime CRITICAL/HIGH advisory is open,
`1` when one is, `3` (BLOCKED) when a scanner or advisory database is unreachable — a blocked scan
is never reported as clean. The script never edits lockfiles; upgrades are proposed in the
evidence document. `--out` may be relative; it is resolved before `pip-audit` runs inside it.
cargo-audit is pinned to `0.23.0`, the first release line that parses the CVSS 4.0 advisories in
the RustSec database (0.21.x stops with `unsupported CVSS version: 4.0`); the blocked reason carries
the scanner's error line.

## Traceability report (SDD-02, SDD-11)

```sh
uv run python scripts/spec/check_traceability.py --release --json > trace.json   # exits 1 while gaps exist
uv run python scripts/spec/trace_report.py trace.json --out docs/evidence/evidence-traceability-report.md
```

`trace_report.py` renders that JSON as Markdown: coverage per family, the release gate and its
gaps, requirements without tests or acceptance links, requirements verified by evidence with the
state of their evidence, and every recorded evidence entry, with titles from
`specs/requirements.yaml` and the Master revision state. It computes no coverage of its own; exit
`2` when the input is not such a report.

## Review scans (NFR-28, NFR-29, SDD-03/05/06/09/10/12)

`uv run python scripts/spec/review_scan.py [--only language,demo-data,workflow] [--since REV] [--json]`
collects facts for the automated review documents in `docs/evidence/`; it decides nothing and always
exits `0` (`2` when the tree is not a git repository).

* `language` — root `README.md` present; Cyrillic lines in English Markdown (everything except
  `docs/ru/`); Cyrillic string literals in first-party Python
  sources; key counts of the Web UI `en`/`ru` message catalogs.
* `demo-data` — in `examples/`, `benchmarks/suites/`, `tests/` and every `tests`, `fixtures`,
  `testdata`, `golden` directory: e-mail domains (addresses outside reserved example domains are
  listed; URL userinfo and SSH remotes are not addresses), credential-shaped strings (private keys,
  cloud/VCS/chat tokens, JWTs, connection strings with an inline password), mentions of the
  proprietary organisation named by NFR-29, and binary files that need a manual look. Matched
  values are never printed: a finding names the file, line and kind only.
* `workflow` — artifacts and front-matter status of every feature spec, required agent rules
  (internal `AGENTS.md`), decision ids (internal register) and ADRs, and from `git log`: commits by
  Conventional Commit type, `feat`/`fix` commits that touch source with and without test changes in
  the same commit, `fix` commits with tests, and commits that changed the Master (from the internal
  checkout's history when it is a git checkout).

Decisions: a commit counts as "with tests" only when the same commit changes a test path, so a
change whose tests landed in a neighbouring `test:` commit is counted without tests — the number is
a lower bound, and test-first order cannot be proven from history at all. Reserved e-mail domains
are RFC 2606/6761 names (`example.*`, `.test`, `.invalid`, `.localhost`, `.local`).

## Data files

* `specs/requirements.yaml` — canonical requirement index (`bugclone.requirements.v1`).
* `specs/traceability.yaml` — requirement → features, code paths, test selectors, acceptance groups.
* `specs/revision-manifest.json` — Master revision, commit, normalized SHA-256 and the maintainer's approval.
* `specs/decision-confirmations.json` — the maintainer's confirmations of the decisions and ADRs.
* `specs/NNN-slug/{spec,plan,tasks}.md` — feature specifications with YAML front matter.

## Linking tests to requirements

```python
@pytest.mark.req("FR-25", "T-13")
def test_three_fresh_matches_and_control_verify() -> None: ...
```

```rust
// req: FR-28, T-07
#[test]
fn composite_fk_cycle_is_condensed() { ... }
```

```ts
test("[T-26] keyboard user can create and cancel a case", async ({ page }) => { ... });
```

Marker arguments must be string literals so they can be traced statically.

## Decisions

| Decision | Reason |
|---|---|
| Benchmark ground truth lives in `benchmarks/suites/<suite>/` (DEC-014 in the internal decision register); `speclib.REPO_MAP`, the drift check, the review scan and the trace use that path instead of the `benchmarks/cases` of Master §14.2. | The locked suites, their oracles and invariants have been there since wave 2; a map entry naming a directory that never existed hid them from every check. |
| `validate.py` fails when a trace `code_paths` or `test_selectors` entry does not exist on disk; the never-created `tests/integration`, `tests/security` and `tests/reliability` selectors were removed from the trace and the task file lists. | A selector that names nothing looks like coverage and proves none (SDD-02). |
| `analyze.py` derives a task's state only from test results given to it (pytest JUnit XML or its own saved list) or from recorded evidence with result `pass`; a test that exists but did not run in the given results does not count. Rust and TypeScript tests count only when their results are given in the same format. | SDD-10 forbids marking work done by file presence; a traced test is not a passing test. |
| `analyze.py` may set a feature to `in_progress` or `implemented`, never to `verified` or `accepted`, and leaves `blocked` alone; it ticks no checklist item and annotates only the two items it can decide. | Verification and acceptance are maintainer decisions (Master §20.6, Constitution I). |
| Saved test results (`--save-results`) keep test keys, counts and the report timestamp only, not the host name or any output. | They are committed as evidence; host details stay out of the repository. |
| Every analyze record says it was produced after implementation started. | It must not read as proof that the analyze step preceded the code (SDD-03). |

## When the Master changes

`validate.py` fails as soon as the Master digest no longer matches the revision manifest. Re-baseline
by writing a new `specs/revision-manifest.json` (revision, commit, digest, approval state), updating
`requirements.yaml` (`master.sha256`, new or changed IDs) and setting affected requirements to
`stale` until their acceptance evidence is re-run (Master §20.5, §20.7).
