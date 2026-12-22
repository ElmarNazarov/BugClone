---
feature: 001-sdd-governance
---

# Tasks: Spec-Driven Development governance and spec guard

## Tasks

### GOV-01 Baseline the Master revision and manifest

- **Requirements:** SDD-01
- **Depends on:** none
- **Files:** docs/specifications/revision-manifest.json, .specify/memory/constitution.md
- **Verify:** `uv run python scripts/spec/validate.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: SDD-01 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)

### GOV-02 Generate the requirement index and traceability map

- **Requirements:** SDD-02, SDD-11
- **Depends on:** GOV-01
- **Files:** specs/requirements.yaml, specs/traceability.yaml
- **Verify:** `uv run python scripts/spec/validate.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: SDD-11 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)

### GOV-03 Author feature specs, plans and tasks for every feature group

- **Requirements:** SDD-03, SDD-12
- **Depends on:** GOV-02
- **Files:** specs/
- **Verify:** `uv run python scripts/spec/validate.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: SDD-03, SDD-12 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)

### GOV-04 Contract drift check and compatibility policy

- **Requirements:** SDD-04, NFR-21
- **Depends on:** none
- **Files:** scripts/spec/check_contract_drift.py, docs/adr/0013-api-and-schema-versioning.md, tests/contract/test_schemas.py, tests/contract/test_spec_tooling.py
- **Verify:** `uv run python scripts/spec/check_contract_drift.py`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_schemas.py::test_schema_is_valid_draft_2020_12`; details in [analyze.md](analyze.md)

### GOV-05 Spec guard and traceability scanner

- **Requirements:** SDD-08, SDD-05
- **Depends on:** GOV-02
- **Files:** scripts/spec/, tests/contract/test_spec_tooling.py
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_spec_tooling.py::test_traceability_collects_python_rust_and_typescript`; details in [analyze.md](analyze.md)

### GOV-06 Agent rules, PR template and change control

- **Requirements:** SDD-06, SDD-07, SDD-09
- **Depends on:** none
- **Files:** .specify/memory/agents.md, .github/pull_request_template.md, .github/ISSUE_TEMPLATE/
- **Verify:** `uv run python scripts/dev/docs_check.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: SDD-07, SDD-09 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)

### GOV-07 Independent review and convergence report per stage

- **Requirements:** SDD-10, SDD-11
- **Depends on:** GOV-05
- **Files:** docs/specifications/decisions.md
- **Verify:** `uv run python scripts/spec/check_traceability.py --release --scope core`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: SDD-10, SDD-11 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)

### GOV-08 Workflow guard for pull requests

- **Requirements:** SDD-03, SDD-05, SDD-12
- **Depends on:** GOV-05
- **Files:** scripts/spec/workflow_guard.py, tests/contract/test_workflow_guard.py, .github/workflows/ci.yml
- **Verify:** `uv run python -m pytest tests/contract/test_workflow_guard.py -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_workflow_guard.py::test_source_outside_every_feature_task_is_rejected`; details in [analyze.md](analyze.md)

### GOV-09 Convergence report

- **Requirements:** SDD-10
- **Depends on:** GOV-05
- **Files:** scripts/spec/convergence.py, tests/contract/test_convergence.py
- **Verify:** `uv run python -m pytest tests/contract/test_convergence.py -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_convergence.py::test_done_task_without_passing_evidence_is_an_unsupported_claim`; details in [analyze.md](analyze.md)
