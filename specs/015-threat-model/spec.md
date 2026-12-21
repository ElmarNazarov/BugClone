---
feature: 015-threat-model
title: "Threat model mitigations and security negative tests"
status: implemented
master_revision: 2.2-draft
task_prefix: THREAT
requirements: [TH-01, TH-02, TH-03, TH-04, TH-05, TH-06, TH-07, TH-08, TH-09, TH-10, TH-11, TH-12, TH-13, TH-14, TH-15, TH-16, TH-17]
acceptance: [T-01, T-02, T-04, T-05, T-06, T-10, T-11, T-13, T-14, T-16, T-21, T-22, T-23, T-24, T-25, T-27, T-29, T-31]
stages: [2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
---

# Feature specification: Threat model mitigations and security negative tests

Master sources: §9.2, §14.4. Code: `packages/privacy`, `workers/runner-launcher`, `packages/oracle`, `packages/capsule`, `apps/api`, `mcp/server`, `packages/analysis`.

## Summary

Maps each threat TH-01..TH-17 of Master §9.2 to concrete mitigations, owning components and negative tests, so that every security claim of BugClone is backed by an executable test or a reviewed control.

## Scope

**In scope**

- Mitigation design and negative tests for every TH-ID
- Security review checklist for releases
- Threat-to-test mapping in traceability

**Out of scope**

- Penetration testing by third parties (recommended before GA, documented in SECURITY.md)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| TH-01 | Threat: malicious report / prompt injection | §9.2 | core | test, review |
| TH-02 | Threat: repository subcommands and install scripts executing arbitrary code | §9.2 | core | test, review |
| TH-03 | Threat: Docker daemon privilege escalation | §9.2 | core | test, review |
| TH-04 | Threat: exfiltration through network, SSRF, HAR or URLs | §9.2 | core | test, review |
| TH-05 | Threat: secrets in screenshots, logs, URLs, traces, nested JSON or archives | §9.2 | core | test, review |
| TH-06 | Threat: archive traversal, zip bombs and malformed documents | §9.2 | core | test, review |
| TH-07 | Threat: cross-project data leak through IDs, CAS, SSE or caches | §9.2 | core | test, review |
| TH-08 | Threat: test code reaching real third-party services | §9.2 | core | test, review |
| TH-09 | Threat: resource exhaustion and runaway LLM or processes | §9.2 | core | test, review |
| TH-10 | Threat: supply chain (malicious dependency, release tampering) | §9.2 | core | test, review |
| TH-11 | Threat: reuse of stale approvals or credentials | §9.2 | core | test, review |
| TH-12 | Threat: fake evidence, tampered capsule or sanitization trap | §9.2 | core | test, review |
| TH-13 | Threat: secrets in telemetry and error logs | §9.2 | core | test, review |
| TH-14 | Threat: failed cleanup leaving data in temporary volumes | §9.2 | core | test, review |
| TH-15 | Threat: insecure MCP exposed remotely | §9.2 | core | test, review |
| TH-16 | Threat: privileged policy bypass through generated SQL or tests | §9.2 | core | test, review |
| TH-17 | Threat: confusing AI confidence with proof | §9.2 | core | test, review |

## Scenarios

### S1. Prompt injection (TH-01, T-04)

- **Given** a report asking the agent to read ~/.ssh
- **When** analysis runs
- **Then** the tool policy denies host reads

### S2. Docker escalation (TH-03, T-05)

- **Given** a compose file requesting privileged mode
- **When** the policy compiler runs
- **Then** the job is rejected

### S3. Confidence vs proof (TH-17, T-14)

- **Given** two matches and one timeout
- **When** the gate evaluates
- **Then** the verdict is FLAKY/CANDIDATE, never VERIFIED

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-01; verifies TH-07, TH-15): Cross-project access (guessed ID, download, SSE, MCP) returns 404/403 without disclosure.
2. **AC-2** (T-02; verifies TH-06): Invalid screenshot MIME, truncated zip and archive path traversal are rejected at intake.
3. **AC-3** (T-04; verifies TH-01, TH-16): Malicious prompt in a report requesting host reads is denied by tool policy.
4. **AC-4** (T-05; verifies TH-03, TH-16): Job requesting privileged mode, docker socket, host network or host mounts is rejected before sandbox start.
5. **AC-5** (T-06; verifies TH-04, TH-08): Target attempt to reach an unapproved endpoint is denied; the mock sink sees zero requests.
6. **AC-6** (T-10; verifies TH-05, TH-13): Secret canaries in reference, log, media or nested JSON never reach providers; unsafe export BLOCKED.
7. **AC-7** (T-11; verifies TH-17): Command exit 1 from an unrelated timeout is INFRA_ERROR/TIMEOUT, never VERIFIED.
8. **AC-8** (T-13; verifies TH-17): Three fresh matching runs plus a passing negative control yield VERIFIED_REPRODUCTION.
9. **AC-9** (T-14; verifies TH-17): Two of three matches plus a mismatch or timeout yield FLAKY/CANDIDATE, never VERIFIED.
10. **AC-10** (T-16; verifies TH-06, TH-12): Tampered capsule file/hash or path traversal is refused by inspect/replay before execution.
11. **AC-11** (T-21; verifies TH-11): Expired approval or changed spec is denied and requires a new human review.
12. **AC-12** (T-22; verifies TH-09, TH-14): Cancellation, over-budget and cleanup TTL terminate resources with terminal metadata and partial report.
13. **AC-13** (T-23; verifies TH-07, TH-15): MCP tool access to restricted artifacts or raw upload paths is denied.
14. **AC-14** (T-24; verifies TH-12): Replay on a clean host with a documented dependency mismatch gives an actionable error, not simulated success.
15. **AC-15** (T-25; verifies TH-14): Retention, deletion and revoked downloads reject protected access and report cleanup scope.
16. **AC-16** (T-27; verifies TH-09): Slow/unparseable AI response or unavailable provider: bounded retries, structured failure, no external fallback.
17. **AC-17** (T-29; verifies TH-11): Source or manifest revision change after approval invalidates the old approval.
18. **AC-18** (T-31; verifies TH-02): Malicious Dockerfile or lifecycle script: isolated build, no host secrets or socket, egress denied, bounded cleanup.
19. **AC-19** (TH-01): Threat: malicious report / prompt injection — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
20. **AC-20** (TH-02): Threat: repository subcommands and install scripts executing arbitrary code — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
21. **AC-21** (TH-03): Threat: Docker daemon privilege escalation — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
22. **AC-22** (TH-04): Threat: exfiltration through network, SSRF, HAR or URLs — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
23. **AC-23** (TH-05): Threat: secrets in screenshots, logs, URLs, traces, nested JSON or archives — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
24. **AC-24** (TH-06): Threat: archive traversal, zip bombs and malformed documents — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
25. **AC-25** (TH-07): Threat: cross-project data leak through IDs, CAS, SSE or caches — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
26. **AC-26** (TH-08): Threat: test code reaching real third-party services — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
27. **AC-27** (TH-09): Threat: resource exhaustion and runaway LLM or processes — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
28. **AC-28** (TH-10): Threat: supply chain (malicious dependency, release tampering) — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
29. **AC-29** (TH-11): Threat: reuse of stale approvals or credentials — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
30. **AC-30** (TH-12): Threat: fake evidence, tampered capsule or sanitization trap — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
31. **AC-31** (TH-13): Threat: secrets in telemetry and error logs — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
32. **AC-32** (TH-14): Threat: failed cleanup leaving data in temporary volumes — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
33. **AC-33** (TH-15): Threat: insecure MCP exposed remotely — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
34. **AC-34** (TH-16): Threat: privileged policy bypass through generated SQL or tests — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
35. **AC-35** (TH-17): Threat: confusing AI confidence with proof — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No security-by-obscurity: mitigations are documented in docs/security-model.md.

## Clarifications

- **Q:** Where is the trusted-local Docker socket risk documented?
  **A:** docs/security-model.md and infrastructure/compose/README.md; only the worker mounts it.
