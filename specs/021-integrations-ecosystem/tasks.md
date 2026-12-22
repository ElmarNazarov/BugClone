---
feature: 021-integrations-ecosystem
---

# Tasks: Integration and extension ecosystem

## Tasks

### ECO-01 Issue and source providers

- **Requirements:** FP-21, FT-17
- **Depends on:** none
- **Files:** adapters/integrations/
- **Verify:** `uv run python -m pytest adapters/integrations -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/integrations/tests/test_github.py::test_issue_import_produces_case_draft_with_evidence_and_no_downloads`; details in [analyze.md](analyze.md)

### ECO-02 Notifications, webhooks and APM imports

- **Requirements:** FP-22, FT-17
- **Depends on:** ECO-01
- **Files:** adapters/integrations/
- **Verify:** `uv run python -m pytest adapters/integrations -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/integrations/tests/test_registry.py::test_registry_lists_every_provider_with_manifest`; details in [analyze.md](analyze.md)

### ECO-03 SDK and MCP contract stability

- **Requirements:** FP-23, FT-19
- **Depends on:** none
- **Files:** packages/sdk-python/, packages/sdk-typescript/, mcp/server/
- **Verify:** `uv run python -m pytest packages/sdk-python mcp/server -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/sdk-python/tests/test_contract_dtos.py::test_public_dtos_are_the_domain_contracts`; details in [analyze.md](analyze.md)

### ECO-04 Trusted adapter registry

- **Requirements:** FP-24, FT-18
- **Depends on:** none
- **Files:** packages/adapter-sdk/
- **Verify:** `uv run python -m pytest packages/adapter-sdk -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/adapter-sdk/tests/test_registry_trust.py::test_unlisted_third_party_plugin_is_rejected_without_import`; details in [analyze.md](analyze.md)
