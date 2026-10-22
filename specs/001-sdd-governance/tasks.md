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
- **Status:** done

### GOV-02 Generate the requirement index and traceability map

- **Requirements:** SDD-02, SDD-11
- **Depends on:** GOV-01
- **Files:** specs/requirements.yaml, specs/traceability.yaml
- **Verify:** `uv run python scripts/spec/validate.py`
- **Status:** done

### GOV-03 Author feature specs, plans and tasks for every feature group

- **Requirements:** SDD-03, SDD-12
- **Depends on:** GOV-02
- **Files:** specs/NNN-*/
- **Verify:** `uv run python scripts/spec/validate.py`
- **Status:** done

### GOV-04 Contract drift check and compatibility policy

- **Requirements:** SDD-04, NFR-21
- **Depends on:** none
- **Files:** scripts/spec/check_contract_drift.py, docs/adr/0013-api-and-schema-versioning.md
- **Verify:** `uv run python scripts/spec/check_contract_drift.py`
- **Status:** done

### GOV-05 Spec guard and traceability scanner

- **Requirements:** SDD-08, SDD-05
- **Depends on:** GOV-02
- **Files:** scripts/spec/, tests/contract/test_spec_tooling.py
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** done

### GOV-06 Agent rules, PR template and change control

- **Requirements:** SDD-06, SDD-07, SDD-09
- **Depends on:** none
- **Files:** .specify/memory/agents.md, .github/pull_request_template.md, .github/ISSUE_TEMPLATE/
- **Verify:** `uv run python scripts/dev/docs_check.py`
- **Status:** in_progress

### GOV-07 Independent review and convergence report per stage

- **Requirements:** SDD-10, SDD-11
- **Depends on:** GOV-05
- **Files:** docs/specifications/decisions.md
- **Verify:** `uv run python scripts/spec/check_traceability.py --release --scope core`
- **Status:** planned
