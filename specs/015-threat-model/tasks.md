---
feature: 015-threat-model
---

# Tasks: Threat model mitigations and security negative tests

## Tasks

### THREAT-01 Prompt-injection and tool policy

- **Requirements:** TH-01, TH-16, TH-17, T-04, T-05, T-11, T-13, T-14
- **Depends on:** none
- **Files:** packages/analysis/, packages/oracle/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: T-05 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### THREAT-02 Build and runtime isolation threats

- **Requirements:** TH-02, TH-03, TH-08, TH-09, TH-14, T-31, T-05, T-06, T-22, T-27, T-25
- **Depends on:** none
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest tests/security -m docker -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: T-22, T-25, T-27, TH-08, TH-09 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### THREAT-03 Exfiltration and secret leakage

- **Requirements:** TH-04, TH-05, TH-13, T-06, T-10
- **Depends on:** none
- **Files:** packages/privacy/, infrastructure/
- **Verify:** `uv run python -m pytest tests/security packages/privacy -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: T-06 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### THREAT-04 Malformed input and tampering

- **Requirements:** TH-06, TH-12, T-02, T-16, T-24
- **Depends on:** none
- **Files:** packages/artifact-store/, packages/capsule/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `packages/capsule/tests/test_inspect.py::test_unsafe_entry_names_rejected`; details in [analyze.md](analyze.md)

### THREAT-05 Isolation, approvals and remote MCP

- **Requirements:** TH-07, TH-11, TH-15, T-01, T-23, T-21, T-29
- **Depends on:** none
- **Files:** apps/api/, mcp/server/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `mcp/server/tests/test_http_transport.py::test_sessions_are_bound_to_the_authenticated_principal`; details in [analyze.md](analyze.md)

### THREAT-06 Supply chain controls

- **Requirements:** TH-10
- **Depends on:** none
- **Files:** .github/workflows/, scripts/dev/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: TH-10 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)
