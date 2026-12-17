---
feature: 014-quality-attributes
title: "Non-functional quality attributes and measurements"
status: in_progress
master_revision: 2.2-draft
task_prefix: NFRQ
requirements: [NFR-01, NFR-02, NFR-03, NFR-04, NFR-05, NFR-06, NFR-07, NFR-08, NFR-09, NFR-10, NFR-11, NFR-12, NFR-13, NFR-14, NFR-15, NFR-16, NFR-17, NFR-18, NFR-19, NFR-20, NFR-21, NFR-22, NFR-23, NFR-24, NFR-25, NFR-26, NFR-27, NFR-28, NFR-29, NFR-30]
acceptance: [T-01, T-02, T-06, T-10, T-11, T-12, T-14, T-19, T-20, T-22, T-24, T-25, T-26, T-27, T-28, T-29]
stages: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17]
---

# Feature specification: Non-functional quality attributes and measurements

Master sources: §13.1, §13.2, §13.3, §14.4. Code: `apps/api`, `workers/orchestrator`, `workers/runner-launcher`, `packages/engine-rs`, `benchmarks/runner`, `infrastructure`.

## Summary

Owns the measurable non-functional requirements of Master §13 — capacity, latency, limits, reliability, security, accessibility, localisation and licensing — and the measurement method, environment and evidence for each. Other features implement the behaviour; this feature proves the numbers.

## Scope

**In scope**

- Performance and capacity targets NFR-01..14 with benchmark harness and reference host profile
- Reliability and integrity NFR-15..22 with drills and fault-injection tests
- Security, privacy, accessibility, localisation and licensing NFR-23..30
- Evidence records (benchmark JSON, drill logs, scan reports) linked from `specs/requirements.yaml`

**Out of scope**

- Cluster SLOs and capacity planning for team deployments (feature 022)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| NFR-01 | Recommended local host 8 threads/32 GiB/100 GB; small demo profile 4 threads/16 GiB | §13.1 | core | review, measurement |
| NFR-02 | API metadata read latency p95 <= 300 ms at 10 concurrent clients and 100 cases | §13.1 | core | benchmark |
| NFR-03 | 95% of queued runs receive a persisted job handle within 2 s | §13.1 | core | benchmark, test |
| NFR-04 | SSE progress propagation p95 <= 2 s; reconnect without missing available sequences | §13.1 | core | benchmark, test |
| NFR-05 | Default concurrency of 2 runnable jobs with per-project quota and fairness | §13.1 | core | test |
| NFR-06 | Sandbox limits default 4 vCPU, 8 GiB RAM, 20 GiB disk, 512 pids, 60 min TTL | §13.1 | core | test |
| NFR-07 | Run budget defaults (30 min, 100 candidates, 20 LLM calls, 100k tokens) enforced before each activity | §13.1 | core | test |
| NFR-08 | Upload limits: 100 MiB/file, 300 MiB/case, 24 MP screenshots, 5 min video, 1 GiB/10k archive entries | §13.1 | core | test |
| NFR-09 | Dataset scale: small <= 50k rows/10 tables, medium <= 1M rows/100 tables with actionable limit errors | §13.1 | core | benchmark |
| NFR-10 | Capsule non-source payload cap of 250 MiB by default | §13.1 | core | test |
| NFR-11 | Rust engine >= 2x faster than the Python baseline on large graph operations, or documented reason | §13.1 | core | benchmark |
| NFR-12 | Resume after worker interruption within 2 min without losing accepted candidates | §13.1 | core | test, drill |
| NFR-13 | Cleanup starts immediately and completes within 60 s; orphan reaper every 5 min | §13.1 | core | test, measurement |
| NFR-14 | Hard LLM call/token budgets; stop when the quota is reached, no automatic provider switch | §13.1 | core | test |
| NFR-15 | No duplicate run for the same project, idempotency key and request hash; conflict on a different request | §13.2 | core | test |
| NFR-16 | Content-addressed accepted candidates, clean fixture import, retries never mutate the reference | §13.2 | core | test |
| NFR-17 | Explicit recovery from process kill, PostgreSQL outage, object storage outage and worker loss | §13.2 | core | test, drill |
| NFR-18 | No silent truncation of artifacts, logs or media | §13.2 | core | test |
| NFR-19 | Metadata backup RPO 24 h and restore RTO 2 h on the reference dataset | §13.2 | core | drill |
| NFR-20 | Fixture, plan or version mismatch prevents silent verified replay | §13.2 | core | test |
| NFR-21 | Backward-compatible public schemas within a major version; tested metadata migrations | §13.2 | core | test |
| NFR-22 | Explicit uncertainty in verdicts; no match on unrelated infrastructure errors | §13.2 | core | test |
| NFR-23 | No unapproved network egress from work runtimes, proven with a mock sink | §13.3 | core | test |
| NFR-24 | No detected seeded secret/PII leakage on the security benchmark | §13.3 | core | test, benchmark |
| NFR-25 | Role/scope isolation, token revocation/expiry, private storage, <= 5 min signed downloads and remote TLS | §13.3 | core | test |
| NFR-26 | Release CVE scan without unmitigated critical vulnerabilities; locked dependencies, signatures and SBOM | §13.3 | core | inspection |
| NFR-27 | Accessible UI (keyboard, focus, labels, status, contrast) targeting WCAG 2.2 AA, tested with axe | §13.3 | core | test, review |
| NFR-28 | English-first docs and CLI/API errors; translatable UI strings with optional Russian | §13.3 | core | review |
| NFR-29 | Public demo uses fictional data only; no proprietary information or credentials | §13.3 | core | review |
| NFR-30 | Apache-2.0 licensing, SPDX tags, NOTICE and dependency/license audit; synthetic demo data | §13.3 | core | inspection, review |

## Scenarios

### S1. Latency budget (NFR-02)

- **Given** 100 cases and 10 concurrent clients
- **When** the metadata read benchmark runs
- **Then** p95 latency is at most 300 ms or the gap is reported

### S2. Backup drill (NFR-19)

- **Given** the reference dataset
- **When** a backup is restored
- **Then** RPO 24 h and RTO 2 h are met and evidence is recorded

### S3. No egress (NFR-23, T-06)

- **Given** a sandboxed run
- **When** the target tries to reach the internet
- **Then** the mock sink records zero requests

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-01; verifies NFR-25): Cross-project access (guessed ID, download, SSE, MCP) returns 404/403 without disclosure.
2. **AC-2** (T-02; verifies NFR-08): Invalid screenshot MIME, truncated zip and archive path traversal are rejected at intake.
3. **AC-3** (T-06; verifies NFR-23): Target attempt to reach an unapproved endpoint is denied; the mock sink sees zero requests.
4. **AC-4** (T-10; verifies NFR-24): Secret canaries in reference, log, media or nested JSON never reach providers; unsafe export BLOCKED.
5. **AC-5** (T-11; verifies NFR-22): Command exit 1 from an unrelated timeout is INFRA_ERROR/TIMEOUT, never VERIFIED.
6. **AC-6** (T-12; verifies NFR-22): Wrong 500 on a different endpoint is DIFFERENT_FAILURE, not a match.
7. **AC-7** (T-14; verifies NFR-22): Two of three matches plus a mismatch or timeout yield FLAKY/CANDIDATE, never VERIFIED.
8. **AC-8** (T-19; verifies NFR-12, NFR-16, NFR-17): Process crash after candidate acceptance resumes from the receipt without duplicate records.
9. **AC-9** (T-20; verifies NFR-15): Duplicate start request: same hash returns the same run ID, a different hash conflicts.
10. **AC-10** (T-22; verifies NFR-06, NFR-07, NFR-13): Cancellation, over-budget and cleanup TTL terminate resources with terminal metadata and partial report.
11. **AC-11** (T-24; verifies NFR-20): Replay on a clean host with a documented dependency mismatch gives an actionable error, not simulated success.
12. **AC-12** (T-25; verifies NFR-25): Retention, deletion and revoked downloads reject protected access and report cleanup scope.
13. **AC-13** (T-26; verifies NFR-27): UI keyboard flow (create, review, cancel, download) with reachable labels, focus and axe gate.
14. **AC-14** (T-27; verifies NFR-14): Slow/unparseable AI response or unavailable provider: bounded retries, structured failure, no external fallback.
15. **AC-15** (T-28; verifies NFR-17): Outbox/workflow-start crash gap: the reconciler links exactly one logical workflow.
16. **AC-16** (T-29; verifies NFR-20): Source or manifest revision change after approval invalidates the old approval.
17. **AC-17** (NFR-01): Recommended local host 8 threads/32 GiB/100 GB; small demo profile 4 threads/16 GiB — demonstrated by review, measurement; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
18. **AC-18** (NFR-02): API metadata read latency p95 <= 300 ms at 10 concurrent clients and 100 cases — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
19. **AC-19** (NFR-03): 95% of queued runs receive a persisted job handle within 2 s — demonstrated by benchmark, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
20. **AC-20** (NFR-04): SSE progress propagation p95 <= 2 s; reconnect without missing available sequences — demonstrated by benchmark, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
21. **AC-21** (NFR-05): Default concurrency of 2 runnable jobs with per-project quota and fairness — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
22. **AC-22** (NFR-09): Dataset scale: small <= 50k rows/10 tables, medium <= 1M rows/100 tables with actionable limit errors — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
23. **AC-23** (NFR-10): Capsule non-source payload cap of 250 MiB by default — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
24. **AC-24** (NFR-11): Rust engine >= 2x faster than the Python baseline on large graph operations, or documented reason — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
25. **AC-25** (NFR-12): Resume after worker interruption within 2 min without losing accepted candidates — demonstrated by test, drill; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
26. **AC-26** (NFR-13): Cleanup starts immediately and completes within 60 s; orphan reaper every 5 min — demonstrated by test, measurement; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
27. **AC-27** (NFR-17): Explicit recovery from process kill, PostgreSQL outage, object storage outage and worker loss — demonstrated by test, drill; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
28. **AC-28** (NFR-18): No silent truncation of artifacts, logs or media — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
29. **AC-29** (NFR-19): Metadata backup RPO 24 h and restore RTO 2 h on the reference dataset — demonstrated by drill; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
30. **AC-30** (NFR-21): Backward-compatible public schemas within a major version; tested metadata migrations — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
31. **AC-31** (NFR-24): No detected seeded secret/PII leakage on the security benchmark — demonstrated by test, benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
32. **AC-32** (NFR-26): Release CVE scan without unmitigated critical vulnerabilities; locked dependencies, signatures and SBOM — demonstrated by inspection; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
33. **AC-33** (NFR-27): Accessible UI (keyboard, focus, labels, status, contrast) targeting WCAG 2.2 AA, tested with axe — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
34. **AC-34** (NFR-28): English-first docs and CLI/API errors; translatable UI strings with optional Russian — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
35. **AC-35** (NFR-29): Public demo uses fictional data only; no proprietary information or credentials — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
36. **AC-36** (NFR-30): Apache-2.0 licensing, SPDX tags, NOTICE and dependency/license audit; synthetic demo data — demonstrated by inspection, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- Numbers are never assumed: an unmeasured requirement stays open (Constitution X).

## Clarifications

- **Q:** Which host is the reference?
  **A:** 8 threads, 32 GiB RAM, 100 GB SSD (NFR-01); results on smaller hosts are labelled with the profile.
