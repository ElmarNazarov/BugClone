---
feature: 002-projects-access-audit
---

# Tasks: Projects, roles, cases, sources, interface parity and audit

## Tasks

### ACCESS-01 Project, membership and role model with permission checks

- **Requirements:** FR-01, G-07, T-01, T-21, T-22, T-25
- **Depends on:** none
- **Files:** apps/api/src/bugclone_api/auth/, migrations/
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** planned

### ACCESS-02 Case and source registration endpoints

- **Requirements:** FR-02, FR-07, T-03, T-20, T-29
- **Depends on:** ACCESS-01
- **Files:** apps/api/src/bugclone_api/routers/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** planned

### ACCESS-03 Audit log, retention classes and deletion receipts

- **Requirements:** FR-43, T-25
- **Depends on:** ACCESS-01
- **Files:** apps/api/src/bugclone_api/audit/
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** planned

### ACCESS-04 Tokens, expiry, revocation, TLS and OIDC

- **Requirements:** FR-47, NFR-25, T-01, T-21, T-25
- **Depends on:** ACCESS-01
- **Files:** apps/api/src/bugclone_api/auth/
- **Verify:** `uv run python -m pytest apps/api tests/security -q`
- **Status:** planned

### ACCESS-05 Interface parity across CLI, SDK, REST and Web

- **Requirements:** FR-40, G-06, T-20, T-26, T-01
- **Depends on:** ACCESS-02
- **Files:** apps/cli/, packages/sdk-python/, apps/web/
- **Verify:** `uv run python -m pytest apps/cli packages/sdk-python -q`
- **Status:** planned

### ACCESS-06 Metadata read latency benchmark

- **Requirements:** NFR-02
- **Depends on:** ACCESS-02
- **Files:** benchmarks/runner/
- **Verify:** `uv run python -m pytest tests/integration -m slow -q`
- **Status:** planned
