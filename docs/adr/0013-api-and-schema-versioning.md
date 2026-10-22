# 0013. Public API and schema versioning

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1 (breaking changes are D2)
* **Requirements:** NFR-21, SDD-04, FR-40, FR-49

## Context

REST, MCP, SDKs, capsules, oracles and adapter manifests are consumed outside the repository. NFR-21
requires backward compatibility within a major version and tested migrations.

## Decision

* Contracts are Pydantic models in `packages/domain`; JSON Schemas (Draft 2020-12, `$id`
  `https://bugclone.dev/schemas/<Model>`) are generated into `schemas/` by
  `bugclone-export-schemas` and never edited by hand.
* Document schemas carry their major version in the file name (`oracle.v1.json`, `capsule.v1.json`);
  the REST API is versioned by path (`/api/v1`).
* Within a major version only additive changes are allowed: new optional fields, new enum members
  only where readers are documented to tolerate them, new endpoints. Removals, renames, type changes
  and new required fields need a new major version and a migration note.
* `just spec-contract-check` fails on drift between models and committed schemas and validates all
  example documents with both the model and the schema.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Hand-written OpenAPI/JSON Schema | Drift between code and contract. |
| Header-based API versioning | Harder to cache, document and test. |

## Consequences

Contract changes land first in their own commit with regenerated schemas (Constitution III).

## Verification

`tests/contract/test_schemas.py`, `scripts/spec/check_contract_drift.py`, migration tests for metadata.
