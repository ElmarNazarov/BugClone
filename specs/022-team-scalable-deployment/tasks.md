---
feature: 022-team-scalable-deployment
---

# Tasks: Team security and scalable deployment

## Tasks

### TEAM-01 Team administration

- **Requirements:** FP-25, FT-20, FT-23
- **Depends on:** none
- **Files:** apps/api/
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FP-25, FT-20 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### TEAM-02 Helm chart and compose team overlay

- **Requirements:** FP-26, FT-20, FT-21, FT-27
- **Depends on:** none
- **Files:** infrastructure/helm/, infrastructure/compose/
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FP-26, FT-20, FT-21, FT-27 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### TEAM-03 Observability, alerting and runbooks

- **Requirements:** FP-27, NFR-19, FT-21, FT-22
- **Depends on:** TEAM-02
- **Files:** infrastructure/prometheus/, infrastructure/grafana/, docs/operator-guide.md
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: NFR-19, FP-27, FT-21, FT-22 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### TEAM-04 Data governance

- **Requirements:** FP-32, FT-23
- **Depends on:** TEAM-01
- **Files:** apps/api/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `apps/api/tests/test_data_governance.py::test_masked_views_follow_field_classification_and_role`; details in [analyze.md](analyze.md)
