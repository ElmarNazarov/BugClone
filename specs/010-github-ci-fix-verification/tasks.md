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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/integrations/tests/test_github.py::test_issue_import_produces_case_draft_with_evidence_and_no_downloads`; details in [analyze.md](analyze.md)

### GHCI-02 CI replay action and fix verification

- **Requirements:** FR-42, T-18, T-24, T-29
- **Depends on:** GHCI-01
- **Files:** adapters/integrations/, apps/cli/
- **Verify:** `uv run python -m pytest tests/e2e -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/integrations/tests/test_github.py::test_issue_import_produces_case_draft_with_evidence_and_no_downloads`; details in [analyze.md](analyze.md)
