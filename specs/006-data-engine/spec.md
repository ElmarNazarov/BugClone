---
feature: 006-data-engine
title: "Constraint graph, reduction and synthetic data engine"
status: in_progress
master_revision: 2.2-draft
task_prefix: DATA
requirements: [G-04, FR-27, FR-28, FR-29, FR-30, FR-31, FR-32, FR-33, FR-34, FR-35, NFR-09, NFR-11, NFR-16]
acceptance: [T-07, T-08, T-09, T-10, T-13, T-19]
stages: [0, 3, 5, 6, 7, 9, 10, 12, 15, 16]
---

# Feature specification: Constraint graph, reduction and synthetic data engine

Master sources: §2.1, §4.4, §13.1, §13.2, §14.4. Code: `packages/engine-rs`, `packages/engine-bridge`, `adapters/datastores`, `packages/privacy`, `workers/orchestrator`.

## Summary

Builds the data side of a reproduction: PostgreSQL introspection, a constraint graph with row closure, dependency-aware reduction, seeded synthetic generation and the candidate loop that keeps only fixtures which satisfy all constraints and still trigger the oracle, guarded by sanitization and leakage gates.

## Scope

**In scope**

- Schema introspection on an approved test copy (FR-27)
- Constraint graph, composite keys, cycles and closure in Rust over JSONL (FR-28, ADR 0002)
- Delta-debugging reduction (FR-29) and seeded synthetic generation with edge-value strategies (FR-30, FR-32)
- Candidate loop with constraint validation and oracle run (FR-31)
- Leakage gates and data modes (FR-33, FR-34) and dataset report (FR-35)
- Scale and performance targets (NFR-09, NFR-11) and content-addressed candidates (NFR-16)

**Out of scope**

- MySQL, SQLite and MongoDB adapters and multi-store datasets (feature 016)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-04 | Synthetic fixtures that preserve the required structure and failure condition (optional approved reduction first) | §2.1 | core | test, demo |
| FR-27 | PostgreSQL schema introspection on an allowed test copy | §4.4 | core | test |
| FR-28 | Constraint graph and row closure with composite FKs, references and cycles | §4.4 | core | test |
| FR-29 | Dependency-aware delta-debugging reduction (1-minimal on exhaustion, best-found otherwise) | §4.4 | core | test |
| FR-30 | Synthetic generator with predicates, seed and domain rules; sensitive values never copied | §4.4 | core | test |
| FR-31 | Candidate loop: generate, validate constraints, import, run oracle, retain or reject | §4.4 | core | test |
| FR-32 | Generation of unicode, boundary, null, decimal, duplicate, date, relation and id values, reproducible by seed | §4.4 | core | test |
| FR-33 | Sanitization and leakage gates: canaries, exact sensitive overlap, secrets and nested payloads | §4.4 | core | test |
| FR-34 | Synthetic-only and approved-reference-reduction data modes | §4.4 | core | test |
| FR-35 | Dataset report: counts, iterations, cache hits, minimization coverage, oracle confidence and limitations | §4.4 | core | test |
| NFR-09 | Dataset scale: small <= 50k rows/10 tables, medium <= 1M rows/100 tables with actionable limit errors | §13.1 | core | benchmark |
| NFR-11 | Rust engine >= 2x faster than the Python baseline on large graph operations, or documented reason | §13.1 | core | benchmark |
| NFR-16 | Content-addressed accepted candidates, clean fixture import, retries never mutate the reference | §13.2 | core | test |

## Scenarios

### S1. Composite FK cycle (FR-28, T-07)

- **Given** a schema with a composite FK cycle
- **When** closure is computed
- **Then** the result is deterministic and constraint-valid

### S2. Reduction (FR-29, T-08)

- **Given** 1000 synthetic rows with one trigger row
- **When** reduction runs
- **Then** the trigger class and its FK closure are retained

### S3. Seed reproducibility (FR-30, T-09)

- **Given** the same seed and schema
- **When** generation runs twice
- **Then** the fixture digests are identical

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-07; verifies G-04, FR-27, FR-28, FR-31): Ill-formed synthetic fixture, FK cycle and composite key are handled deterministically.
2. **AC-2** (T-08; verifies G-04, FR-29, FR-35): One trigger among 1000 synthetic rows: reduction retains the trigger class and FK closure.
3. **AC-3** (T-09; verifies G-04, FR-30, FR-32): Same-seed synthetic generation yields a reproducible fixture digest with passing constraints.
4. **AC-4** (T-10; verifies FR-33, FR-34): Secret canaries in reference, log, media or nested JSON never reach providers; unsafe export BLOCKED.
5. **AC-5** (T-13; verifies FR-31): Three fresh matching runs plus a passing negative control yield VERIFIED_REPRODUCTION.
6. **AC-6** (T-19; verifies NFR-16): Process crash after candidate acceptance resumes from the receipt without duplicate records.
7. **AC-7** (G-04): Synthetic fixtures that preserve the required structure and failure condition (optional approved reduction first) — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
8. **AC-8** (NFR-09): Dataset scale: small <= 50k rows/10 tables, medium <= 1M rows/100 tables with actionable limit errors — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
9. **AC-9** (NFR-11): Rust engine >= 2x faster than the Python baseline on large graph operations, or documented reason — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No copying of production values: synthetic-only is the default (ADR 0006).

## Clarifications

- **Q:** Is a Rust toolchain required?
  **A:** For building the engine; the Python bridge reports BLOCKED with remediation when the engine binary is missing.
