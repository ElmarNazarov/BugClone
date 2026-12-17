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

Test selectors (traceability): `apps/api/tests`, `apps/cli/tests`, `packages/sdk-python/tests`, `mcp/server/tests`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `workers/orchestrator/tests`, `workers/runner-launcher/tests`, `benchmarks/runner/tests`, `tests/contract`, `packages/privacy/tests`, `packages/capsule/tests`, `packages/artifact-store/tests`, `adapters/apps/tests`, `adapters/integrations/tests`, `packages/domain/tests`, `packages/sdk-typescript/tests`, `tests/e2e`, `packages/oracle/tests`, `packages/browser-runner`, `packages/analysis/tests`, `adapters/llm/tests`, `packages/adapter-sdk/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
