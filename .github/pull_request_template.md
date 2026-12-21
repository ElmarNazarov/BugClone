## Summary

<!-- What changes and why, in two or three sentences. -->

## Requirements and specifications (SDD-07)

- Requirement IDs: <!-- e.g. FR-25, T-13, NFR-22 -->
- Feature spec(s): <!-- e.g. specs/005-oracle-verification/spec.md -->
- Tasks completed: <!-- e.g. ORACLE-06 -->
- Change-control level: <!-- D0 editorial | D1 technical | D2 scope/threshold/contract (needs maintainer approval) | D3 blocker -->

## Tests

- [ ] New or changed behaviour is covered by tests marked with `@pytest.mark.req(...)` (Rust `// req:`, TypeScript `[ID]`).
- [ ] Tests were written before the implementation for behavioural changes (Constitution IV).
- [ ] Skipped or blocked tests are listed below with their reason.
- [ ] `just spec-workflow` passes: every `feat`/`fix`/`perf` commit has its test in the same or an earlier commit, every `fix` a regression test with a requirement marker (or a `Regression-Test: <path>` trailer), and changed source belongs to an unblocked task of a feature with a consistent `analyze.md`. Exceptions carry a `TDD-Exempt: <reason>` trailer (SDD-03, SDD-05, SDD-12).

<!-- Commands run and results, e.g. `uv run python -m pytest packages/oracle -q` → 42 passed -->

## Contract diff

- [ ] No public contract change.
- [ ] Public contract changed: domain models updated first, `schemas/` regenerated, `just spec-contract-check` passes, compatibility noted.

## Security and privacy notes

<!-- Effects on sandboxing, network egress, approvals, secrets, PII, data retention or the threat model (TH-IDs). Write "none" if not applicable. -->

## Evidence

<!-- Links to CI runs, benchmark JSON, drill logs or screenshots. Never paste secrets or real personal data. -->

## Checklist

- [ ] `just check` passes (lint, type check, spec check, contract drift).
- [ ] `just test-unit`, `just test-contract` and `just spec-trace` pass.
- [ ] Documentation and `CHANGELOG.md` updated where user-visible.
- [ ] No secrets, tokens, real customer data or generated build outputs are committed.
