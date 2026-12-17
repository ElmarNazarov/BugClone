---
feature: 019-source-analysis-fix-lab
---

# Implementation plan: Source investigation, fix laboratory and model ecosystem

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/analysis` index and lab; `adapters/llm`; SDKs in `packages/sdk-python` and `packages/sdk-typescript`; MCP contracts.

## Contracts

CodeReference (file, line, sha), PatchProposal, SDK APIs.

## Data model

code_index (per commit), patch_proposals.

## Security and privacy

Index is local; source never leaves the host without consent.

## Failure handling

Unavailable model → structured failure; index mismatch → re-index.

## Test strategy

Index tests on fixture repos, lab end-to-end on demo app, SDK contract tests.

Test selectors (traceability): `packages/analysis/tests`, `adapters/llm/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript`, `mcp/server/tests`, `adapters/integrations/tests`, `apps/api/tests`, `apps/cli/tests`, `workers/orchestrator/tests`, `packages/adapter-sdk/tests`, `packages/domain/tests`, `packages/oracle/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
