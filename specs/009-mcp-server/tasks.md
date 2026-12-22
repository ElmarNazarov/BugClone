---
feature: 009-mcp-server
---

# Tasks: MCP server over stdio and Streamable HTTP

## Tasks

### MCP-01 MCP tools and resources over the API service

- **Requirements:** FR-41, G-06, T-01, T-21, T-23, T-27, T-26
- **Depends on:** none
- **Files:** mcp/server/, apps/web/e2e/keyboard-flow.spec.ts
- **Verify:** `uv run python -m pytest mcp/server -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `mcp/server/tests/test_http_transport.py::test_complete_tool_flow_over_streamable_http_with_truncation`; details in [analyze.md](analyze.md)

### MCP-02 Streamable HTTP transport with auth and origin checks

- **Requirements:** FR-41, T-01, T-21, T-23, T-27
- **Depends on:** MCP-01
- **Files:** mcp/server/
- **Verify:** `uv run python -m pytest mcp/server tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `mcp/server/tests/test_contract.py::test_every_specified_tool_exists_with_its_required_arguments`; details in [analyze.md](analyze.md)
