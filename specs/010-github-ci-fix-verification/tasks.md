---
feature: 010-github-ci-fix-verification
---

# Tasks: GitHub integration, CI replay action and fix verification

## Tasks

### GHCI-01 GitHub issue importer and approval-gated publishing

- **Requirements:** FR-42, T-18, T-24, T-29
- **Depends on:** none
- **Files:** adapters/integrations/
- **Verify:** `uv run python -m pytest adapters/integrations -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: T-18, T-24 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### GHCI-02 CI replay action and fix verification

- **Requirements:** FR-42, T-18, T-24, T-29
- **Depends on:** GHCI-01
- **Files:** adapters/integrations/, apps/cli/
- **Verify:** `uv run python -m pytest tests/e2e -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: T-24 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)
