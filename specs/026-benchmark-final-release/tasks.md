---
feature: 026-benchmark-final-release
---

# Tasks: Full benchmark, compatibility freeze and final release

## Tasks

### GA-01 Portable multi-runtime capsule acceptance

- **Requirements:** FP-28, FT-24
- **Depends on:** none
- **Files:** packages/capsule/
- **Verify:** `uv run python -m pytest packages/capsule tests/e2e -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `packages/capsule/tests/test_portability.py::test_image_refs_and_the_dependency_graph_are_exact`; details in [analyze.md](analyze.md)

### GA-02 Locked benchmark and methodology

- **Requirements:** FP-29, FT-25
- **Depends on:** none
- **Files:** benchmarks/runner/, benchmarks/suites/, docs/benchmark.md
- **Verify:** `uv run python -m pytest benchmarks/runner -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `benchmarks/runner/tests/test_cli.py::test_list_json_selects_by_pattern_split_and_app`; details in [analyze.md](analyze.md)

### GA-03 Final release and independent installs

- **Requirements:** FP-30, G-08, FT-27, T-30
- **Depends on:** GA-02
- **Files:** .github/workflows/release.yml, scripts/dev/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: G-08, T-30, FP-30, FT-27 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### GA-04 Accessibility, localisation and governance evidence

- **Requirements:** FP-31, FP-32, FT-26, FT-23
- **Depends on:** none
- **Files:** apps/web/, docs/ru/, apps/api/
- **Verify:** `pnpm -r test`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FP-31, FT-26 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)
