---
feature: 003-intake-evidence-privacy
---

# Implementation plan: Artifact intake, evidence extraction and privacy sanitization

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`apps/api` streams uploads into `packages/artifact-store` (CAS, SHA-256). `workers/media-worker` parses media and documents in a sandbox and emits facts. `packages/privacy` scans and redacts; `packages/analysis` builds the case summary and clarification list.

## Contracts

`ArtifactRecord`, `Fact` with `EvidenceRef`, `PrivacyScanResult`, `ClarificationRequest`; schemas in `schemas/`.

## Data model

artifacts (sha256, size, mime, source_type, uploader, content_level, project_id), facts, scan_results, redaction_maps (local only).

## Security and privacy

Parsers run without network and with size/time limits; archives are checked for traversal and expansion ratio; redaction maps never leave the host; logs contain digests only.

## Failure handling

Typed rejections (`UNSUPPORTED_TYPE`, `TOO_LARGE`, `ARCHIVE_UNSAFE`, `PARSE_FAILED`), never partial silent acceptance.

## Test strategy

Parser fuzz and fixture tests, canary leak tests across all egress paths, size-limit boundary tests.

Test selectors (traceability): `workers/media-worker/tests`, `packages/privacy/tests`, `packages/artifact-store/tests`, `packages/analysis/tests`, `apps/api/tests`, `apps/cli/tests`, `packages/domain/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`, `adapters/llm/tests`, `benchmarks/runner/tests`, `workers/orchestrator/tests`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `tests/contract`, `packages/capsule/tests`, `workers/runner-launcher/tests`, `mcp/server/tests`, `packages/oracle/tests`, `packages/browser-runner`, `tests/e2e`, `adapters/integrations/tests`, `packages/engine-rs`, `packages/engine-bridge/tests`, `adapters/datastores/tests`, `adapters/dependencies/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
