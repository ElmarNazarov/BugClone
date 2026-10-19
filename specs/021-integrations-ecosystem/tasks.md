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
- **Status:** planned

### ECO-02 Notifications, webhooks and APM imports

- **Requirements:** FP-22, FT-17
- **Depends on:** ECO-01
- **Files:** adapters/integrations/
- **Verify:** `uv run python -m pytest adapters/integrations -q`
- **Status:** planned

### ECO-03 SDK and MCP contract stability

- **Requirements:** FP-23, FT-19
- **Depends on:** none
- **Files:** packages/sdk-python/, packages/sdk-typescript/, mcp/server/
- **Verify:** `uv run python -m pytest packages/sdk-python mcp/server -q`
- **Status:** planned

### ECO-04 Trusted adapter registry

- **Requirements:** FP-24, FT-18
- **Depends on:** none
- **Files:** packages/adapter-sdk/
- **Verify:** `uv run python -m pytest packages/adapter-sdk -q`
- **Status:** planned
