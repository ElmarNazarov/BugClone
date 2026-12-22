# Automated agent record: task states re-derived after the gate-gap work

**Report committed** 2026-12-22

> **Automated agent record, pending maintainer acceptance.** Task states were derived by
> `scripts/spec/analyze.py --update-tasks --write`, not set by hand. Nothing here accepts evidence.

| Field | Value |
|---|---|
| Tree | `main` at `3b4ad65efb71` (after PRs #19-#42) plus this branch |
| Host | Windows 11 Pro, Python 3.12.9 (uv workspace) |
| Fresh run | `python -m pytest -q -m "not integration and not docker and not e2e and not slow" --junitxml=build/final-unit.xml`: 3404 passed, 23 skipped, 0 failed |
| Skips | missing `bugclone-engine` binary on the host (engine-backed tests run in CI with the engine image), Windows has no POSIX permission bits, no symlink privilege |
| Recorded runs also used | Vitest/Playwright and Docker results saved by the runs recorded in open-tasks-001-005, open-tasks-006-012, open-tasks-013-022, fp-06-composite, fp-06-orchestrator-barrier, discovery-handoff, discovery-recall and fp29 evidence (`docs/evidence/data/*results*.json`) |
| Saved results | [data/final-unit-results-2026-12-22.json](data/final-unit-results-2026-12-22.json) |

## Result

118 of 126 tasks are derived `done`; 8 stay `in_progress`. The only state change in this run is
MCP-01 (T-26 is proven by the recorded Playwright keyboard-flow run). No task regressed.

| Open task | Missing proof | Owner |
|---|---|---|
| GOV-01 | SDD-01: Master revision approval | maintainer |
| GOV-02 | SDD-11: every mandatory requirement accepted | maintainer, last |
| GOV-03 | SDD-03, SDD-12: history cannot be changed; §20.7 change request or rework | maintainer |
| GOV-06 | SDD-07, SDD-09: decisions and ADRs confirmed | maintainer |
| GOV-07 | SDD-10 independent review, SDD-11 | independent person, maintainer |
| REL-03 | NFR-26 evidence not accepted; 6 CRITICAL without a Debian fix (PR #28) | maintainer |
| REL-04 | NFR-30 evidence not accepted; LGPL/MPL decision | maintainer |
| GA-03 | FP-30 final release: no passing test, release not cut | maintainer |

## Also in this change

`workers/orchestrator/tests/test_lifecycle.py::test_cancel_before_claim_and_during_a_run` no longer
claims FR-27 (PostgreSQL schema introspection); it tests run cancellation (T-22, G-07). FR-27 keeps its
introspection tests in `adapters/datastores`.
