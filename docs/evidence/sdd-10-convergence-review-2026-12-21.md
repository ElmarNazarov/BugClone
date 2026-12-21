# Automated agent review: convergence report (SDD-10)

**Report committed** 2026-12-21

> **Automated agent review, pending maintainer acceptance.** An automated agent added a convergence
> report generator, ran the unit and contract suites and produced the report below. Neither this
> document nor the report is the *independent* code/spec review SDD-10 asks for; they accept nothing.

| Field | Value |
|---|---|
| Requirement | Master §20.6: SDD-10 |
| Earlier records | [evidence-review-sdd.md](evidence-review-sdd.md) (fail: no independent review or convergence report), [wave4-bench-docs-sdd-review.md](wave4-bench-docs-sdd-review.md) (partial: task states follow passing tests; no independent review or convergence report) |
| Reviewed tree | branch `fix/sdd-gaps` at `6084eef` (base `main` `2779338`) |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12.9 (uv workspace) |

## 1. What SDD-10 asks and what was missing

SDD-10 has three parts: (a) an independent code/spec review, (b) a convergence report that presents
evidence for every claimed function, (c) tasks are not marked done because a file or lines of code
exist. Part (c) was met in wave 4 (task states derived from a passing test run by
`scripts/spec/analyze.py`). Parts (a) and (b) were missing.

## 2. What was changed

| Change | Where |
|---|---|
| Convergence report generator: lists every claim (task recorded `done`, feature or requirement in `implemented`/`verified`/`accepted`) with the passing test or recorded `pass` evidence that supports it; `verified`/`accepted` also need maintainer-accepted evidence; exit 1 when a claim is unsupported or no test results are given | [scripts/spec/convergence.py](../../scripts/spec/convergence.py), tests in [tests/contract/test_convergence.py](../../tests/contract/test_convergence.py) (5 tests) |
| Feature spec first: scenario S6 and task GOV-09 in 001 | [specs/001-sdd-governance/](../../specs/001-sdd-governance/spec.md) |
| Task states re-derived from the run below for 001 and 018 (GOV-08, GOV-09 and ASYNC-04 became `done`, GOV-03 `in_progress`); all 26 analyze records rewritten from the same run | `specs/*/tasks.md`, `specs/*/analyze.md` |

## 3. What was run

| # | Command | Result |
|---|---|---|
| 1 | `uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration" --junitxml <scratch>/sdd-junit-2026-12-21.xml` (2026-12-21 11:14:34Z-11:22:49Z, tree `6084eef`) | 3135 collected: 3132 passed, 0 failed, 3 skipped (symbolic links not permitted on this host), 167 deselected |
| 2 | `uv run python scripts/spec/analyze.py --results <scratch>/sdd-junit-2026-12-21.xml --save-results docs/evidence/data/sdd-test-results-2026-12-21.json` | passing test keys kept in [data/sdd-test-results-2026-12-21.json](data/sdd-test-results-2026-12-21.json) (no output, no host name) |
| 3 | `uv run python scripts/spec/analyze.py --results docs/evidence/data/sdd-test-results-2026-12-21.json --results-ref docs/evidence/sdd-10-convergence-review-2026-12-21.md --update-tasks --write` (task changes kept for 001 and 018), then `--check` | 26 records `consistent`, 0 errors |
| 4 | `uv run python scripts/spec/convergence.py --results docs/evidence/data/sdd-test-results-2026-12-21.json --results-ref docs/evidence/sdd-10-convergence-review-2026-12-21.md --out docs/evidence/convergence-report-2026-12-21.md` | [convergence-report-2026-12-21.md](convergence-report-2026-12-21.md): 68 claims (64 tasks done, 4 features implemented, 0 requirements in a claiming state), 68 supported, 0 unsupported |

Docker, end-to-end, slow and integration suites, Rust and TypeScript suites were **not** run, so
requirements proven only by them keep their tasks `in_progress` (59 tasks).

## 4. Result

| Part | Finding |
|---|---|
| (a) independent review | Not done. No review by a person or reviewer independent of the authoring agents exists in the repository. |
| (b) convergence report | Exists and converges: every one of the 68 claims is backed by a test that passed in run 1 inside the task's files, or by recorded `pass` evidence. The report checks that evidence exists, not that it is adequate: whether a passing test really proves the claimed function is the reviewer's question. |
| (c) not done by file presence | Met (unchanged since wave 4): a task is `done` only with a passing test for every ID it lists. |

**SDD-10: partial** — the convergence report and evidence-based task states exist; the independent
code/spec review does not, and an agent cannot provide it.

## 5. What stays for the maintainer

1. Commission the independent code/spec review (a person, or a reviewer independent of the authoring
   agents) with [convergence-report-2026-12-21.md](convergence-report-2026-12-21.md), the analyze
   records and this folder as input, and record its outcome.
2. Run the Docker, end-to-end, Rust and TypeScript suites with JUnit output so the remaining 59
   `in_progress` tasks can be derived from evidence.
3. Accept or reject this evidence (agents never set `accepted: true`).
