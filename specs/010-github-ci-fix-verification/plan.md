---
feature: 010-github-ci-fix-verification
---

# Implementation plan: GitHub integration, CI replay action and fix verification

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`adapters/integrations/github` (REST client, webhook verification); a composite GitHub Action invoking `bugclone replay`.

## Contracts

`IssueImport`, `PatchVerification` result JSON, action inputs/outputs.

## Data model

integrations (provider, scope, token reference), imports, publications (approval id).

## Security and privacy

Tokens referenced by name, never stored in logs; webhook signatures verified; publishing requires an approval.

## Failure handling

Rate limits and auth errors are typed; publishing failures are retried idempotently.

## Test strategy

Recorded API fixtures, action tests in a sample repository workflow.

Test selectors (traceability): `adapters/integrations/tests`, `apps/cli/tests`, `workers/orchestrator/tests`, `tests/e2e`, `packages/oracle/tests`, `packages/browser-runner`, `packages/analysis/tests`, `packages/capsule/tests`, `adapters/apps/tests`, `benchmarks/runner/tests`, `workers/runner-launcher/tests`, `apps/api/tests`, `tests/contract`, `packages/privacy/tests`, `mcp/server/tests`, `packages/sdk-python/tests`, `workers/media-worker/tests`, `packages/artifact-store/tests`, `packages/domain/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
