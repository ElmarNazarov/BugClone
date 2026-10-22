---
feature: 009-mcp-server
---

# Tasks: MCP server over stdio and Streamable HTTP

## Tasks

### MCP-01 MCP tools and resources over the API service

- **Requirements:** FR-41, G-06, T-01, T-21, T-23, T-27, T-26
- **Depends on:** none
- **Files:** mcp/server/
- **Verify:** `uv run python -m pytest mcp/server -q`
- **Status:** planned

### MCP-02 Streamable HTTP transport with auth and origin checks

- **Requirements:** FR-41, T-01, T-21, T-23, T-27
- **Depends on:** MCP-01
- **Files:** mcp/server/
- **Verify:** `uv run python -m pytest mcp/server tests/security -q`
- **Status:** planned
