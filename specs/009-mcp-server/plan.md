---
feature: 009-mcp-server
---

# Implementation plan: MCP server over stdio and Streamable HTTP

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`mcp/server` (Python MCP SDK) maps tools to API service calls using the caller's token; HTTP transport behind Caddy in team mode.

## Contracts

MCP tool schemas derived from `packages/domain` DTOs; versioned with the API.

## Data model

No own persistence; uses API resources.

## Security and privacy

Origin checks and token auth on HTTP; stdio inherits the local user's token; outputs are redacted views.

## Failure handling

Tool errors map to MCP error results with problem-type codes.

## Test strategy

Contract tests for tool schemas, security tests for cross-project and restricted access.

Test selectors (traceability): `mcp/server/tests`, `tests/security`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task.
- [x] Acceptance groups are mapped in `specs/traceability.yaml`.
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
