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
- **Status:** planned

### GA-02 Locked benchmark and methodology

- **Requirements:** FP-29, FT-25
- **Depends on:** none
- **Files:** benchmarks/runner/, benchmarks/suites/, docs/benchmark.md
- **Verify:** `uv run python -m pytest benchmarks/runner -q`
- **Status:** planned

### GA-03 Final release and independent installs

- **Requirements:** FP-30, G-08, FT-27, T-30
- **Depends on:** GA-02
- **Files:** .github/workflows/release.yml, scripts/dev/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** planned

### GA-04 Accessibility, localisation and governance evidence

- **Requirements:** FP-31, FP-32, FT-26, FT-23
- **Depends on:** none
- **Files:** apps/web/, docs/ru/, apps/api/
- **Verify:** `pnpm -r test`
- **Status:** planned
