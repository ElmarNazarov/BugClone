---
feature: 014-quality-attributes
---

# Tasks: Non-functional quality attributes and measurements

## Tasks

### NFRQ-01 Reference host profile and capacity checks

- **Requirements:** NFR-01, NFR-09
- **Depends on:** none
- **Files:** benchmarks/runner/, apps/cli/
- **Verify:** `uv run python -m pytest benchmarks/runner -q`
- **Status:** planned

### NFRQ-02 Latency and throughput benchmarks

- **Requirements:** NFR-02, NFR-03, NFR-04, NFR-05
- **Depends on:** NFRQ-01
- **Files:** benchmarks/runner/
- **Verify:** `uv run python -m pytest benchmarks/runner -m slow -q`
- **Status:** planned

### NFRQ-03 Limits and budgets verification

- **Requirements:** NFR-06, NFR-07, NFR-08, NFR-10, NFR-14, T-22, T-02, T-27
- **Depends on:** none
- **Files:** tests/integration/
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** planned

### NFRQ-04 Engine performance comparison

- **Requirements:** NFR-11
- **Depends on:** NFRQ-01
- **Files:** benchmarks/runner/, packages/engine-rs/
- **Verify:** `uv run python -m pytest benchmarks/runner -m slow -q`
- **Status:** planned

### NFRQ-05 Reliability drills

- **Requirements:** NFR-12, NFR-13, NFR-15, NFR-16, NFR-17, NFR-19, T-19, T-22, T-20, T-28
- **Depends on:** none
- **Files:** tests/reliability/
- **Verify:** `uv run python -m pytest tests/reliability -q`
- **Status:** planned

### NFRQ-06 Integrity and compatibility

- **Requirements:** NFR-18, NFR-20, NFR-21, NFR-22, T-24, T-29, T-11, T-12, T-14
- **Depends on:** none
- **Files:** tests/contract/, tests/integration/
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** planned

### NFRQ-07 Security and privacy proofs

- **Requirements:** NFR-23, NFR-24, NFR-25, NFR-26, T-06, T-10, T-01, T-25
- **Depends on:** none
- **Files:** tests/security/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** planned

### NFRQ-08 Accessibility, localisation, demo data and licensing

- **Requirements:** NFR-27, NFR-28, NFR-29, NFR-30, T-26
- **Depends on:** none
- **Files:** apps/web/, docs/, examples/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** planned
