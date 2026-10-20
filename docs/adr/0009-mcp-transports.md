# 0009. MCP over stdio and Streamable HTTP with REST-equivalent authorization

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** FR-41, TH-07, TH-15, T-01, T-21, T-23

## Context

AI clients (IDEs, desktop assistants, agents) integrate through the Model Context Protocol. A remote
MCP endpoint is a high-value target (TH-15).

## Decision

* `mcp/server` (`bugclone_mcp`) supports **stdio** (`bugclone mcp serve --transport stdio`, local
  user's token) and **Streamable HTTP** on port 7462, path `/mcp`.
* Every tool call is authorized by the same service layer as REST, with the caller's token and
  project scope; MCP never decides approvals and never returns restricted artifacts or raw upload paths.
* Local mode binds 127.0.0.1 and validates `Origin`; remote exposure happens only behind TLS (Caddy in
  the team overlay, Ingress in Helm) with bearer tokens or OIDC.
* The legacy HTTP+SSE transport is not offered.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Separate MCP permission model | Divergence from REST would create bypasses. |
| stdio only | Excludes remote/team agents. |

## Consequences

Tool schemas are generated from domain DTOs and versioned with the API.

## Verification

MCP security tests (T-01, T-21, T-23), contract tests on tool schemas.
