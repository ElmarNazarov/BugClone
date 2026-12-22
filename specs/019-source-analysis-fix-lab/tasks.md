---
feature: 019-source-analysis-fix-lab
---

# Tasks: Source investigation, fix laboratory and model ecosystem

## Tasks

### SOURCE-01 Commit-bound code index

- **Requirements:** FP-16, FT-13
- **Depends on:** none
- **Files:** packages/analysis/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/analysis/tests/test_analysis_codeindex.py::test_routes_for_all_supported_frameworks`; details in [analyze.md](analyze.md)

### SOURCE-02 Fix laboratory

- **Requirements:** FP-17, FT-12
- **Depends on:** SOURCE-01
- **Files:** packages/analysis/, workers/orchestrator/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_fix_proposals.py::test_a_checked_diff_is_stored_with_file_contents_and_never_applied`; details in [analyze.md](analyze.md)

### SOURCE-03 Developer platform

- **Requirements:** FP-23, FT-19
- **Depends on:** none
- **Files:** packages/sdk-python/, packages/sdk-typescript/, mcp/server/
- **Verify:** `uv run python -m pytest packages/sdk-python mcp/server -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/sdk-python/tests/test_contract_dtos.py::test_public_dtos_are_the_domain_contracts`; details in [analyze.md](analyze.md)
