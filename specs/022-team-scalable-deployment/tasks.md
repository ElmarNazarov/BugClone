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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_me_scopes.py::test_me_reports_unknown_stored_scopes_without_granting_them`; details in [analyze.md](analyze.md)

### TEAM-02 Helm chart and compose team overlay

- **Requirements:** FP-26, FT-20, FT-21, FT-27
- **Depends on:** none
- **Files:** infrastructure/helm/, infrastructure/compose/, tests/contract/test_infrastructure.py, workers/orchestrator/tests/test_durability.py
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_infrastructure.py::test_chart_versions_and_default_values_match_schema`; details in [analyze.md](analyze.md)

### TEAM-03 Observability, alerting and runbooks

- **Requirements:** FP-27, NFR-19, FT-21, FT-22
- **Depends on:** TEAM-02
- **Files:** infrastructure/prometheus/, infrastructure/grafana/, docs/operator-guide.md, tests/contract/test_infrastructure.py, apps/api/tests/test_backup_restore.py, workers/orchestrator/tests/test_durability.py
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_backup_pg_tools.py::test_pg_tool_prefers_a_client_with_the_server_major_version`; details in [analyze.md](analyze.md)

### TEAM-04 Data governance

- **Requirements:** FP-32, FT-23
- **Depends on:** TEAM-01
- **Files:** apps/api/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_data_governance.py::test_masked_views_follow_field_classification_and_role`; details in [analyze.md](analyze.md)
