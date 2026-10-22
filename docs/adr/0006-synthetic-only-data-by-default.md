# 0006. Synthetic-only data by default

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1 (privacy boundary — changes are D2)
* **Requirements:** G-04, FR-30, FR-33, FR-34, NFR-24, NFR-29, TH-05, T-10

## Context

Data-dependent bugs need data that triggers them, but copying production data into fixtures, prompts
or capsules is the most likely privacy failure of the product.

## Decision

* The default data mode is **synthetic-only**: fixtures are generated from schema, constraints,
  predicates, domain rules and a seed. No value of a reference dataset is copied.
* **Approved reference reduction** is an explicit, approval-gated mode: an allowed *test copy* may be
  reduced inside the sandbox; the result must still pass leakage gates before export.
* Leakage gates check canaries, exact overlap with sensitive values, secrets and nested payloads
  before anything leaves the sandbox or reaches a model provider (FR-33).
* Demos, tests and benchmarks use fictional data only (NFR-29).

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Masking production copies | Masking leaks structure and rare values; hard to prove safe. |
| Allow raw reference data with consent | Too easy to misuse; kept only as approved reduction inside the sandbox. |

## Consequences

* Some bugs cannot be reproduced without real distributions; the dataset report states the limitation
  instead of weakening the rule.

## Verification

Canary tests across all egress paths (T-10), security benchmark (NFR-24).
