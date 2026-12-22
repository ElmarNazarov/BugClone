---
feature: 002-projects-access-audit
---

# Tasks: Projects, roles, cases, sources, interface parity and audit

## Tasks

### ACCESS-01 Project, membership and role model with permission checks

- **Requirements:** FR-01, G-07, T-01, T-21, T-22, T-25
- **Depends on:** none
- **Files:** apps/api/src/bugclone_api/auth.py, apps/api/src/bugclone_api/rbac.py, apps/api/src/bugclone_api/services/access.py, migrations/
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_approvals.py::test_single_use_approval_cannot_be_reused`; details in [analyze.md](analyze.md)

### ACCESS-02 Case and source registration endpoints

- **Requirements:** FR-02, FR-07, T-03, T-20, T-29
- **Depends on:** ACCESS-01
- **Files:** apps/api/src/bugclone_api/routers/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_projects_tokens.py::test_case_create_patch_and_idempotency`; details in [analyze.md](analyze.md)

### ACCESS-03 Audit log, retention classes and deletion receipts

- **Requirements:** FR-43, T-25
- **Depends on:** ACCESS-01
- **Files:** apps/api/src/bugclone_api/services/audit.py, apps/api/src/bugclone_api/services/retention.py, apps/api/src/bugclone_api/services/deletion.py
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_approvals.py::test_case_deletion_requires_an_approved_delete_case_approval`; details in [analyze.md](analyze.md)

### ACCESS-04 Tokens, expiry, revocation, TLS and OIDC

- **Requirements:** FR-47, NFR-25, T-01, T-21, T-25
- **Depends on:** ACCESS-01
- **Files:** apps/api/src/bugclone_api/auth.py, apps/api/src/bugclone_api/services/tokens.py
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_approvals.py::test_service_principals_can_never_decide`; details in [analyze.md](analyze.md)

### ACCESS-05 Interface parity across CLI, SDK, REST and Web

- **Requirements:** FR-40, G-06, T-20, T-26, T-01
- **Depends on:** ACCESS-02
- **Files:** apps/cli/, packages/sdk-python/, apps/web/
- **Verify:** `uv run python -m pytest apps/cli packages/sdk-python -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/sdk-python/tests/test_real_api.py::test_paged_case_lists_keep_list_semantics_and_cursor`; details in [analyze.md](analyze.md)

### ACCESS-06 Metadata read latency benchmark

- **Requirements:** NFR-02
- **Depends on:** ACCESS-02
- **Files:** benchmarks/runner/
- **Verify:** `uv run python -m pytest tests/integration -m slow -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `benchmarks/runner/tests/test_nfr.py::test_latency_percentiles_interpolate_linearly`; details in [analyze.md](analyze.md)
