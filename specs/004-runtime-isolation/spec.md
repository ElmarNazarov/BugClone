---
feature: 004-runtime-isolation
title: "App runtime, launch policy and sandbox isolation"
status: implemented
master_revision: 2.2-draft
task_prefix: RUNTIME
requirements: [G-02, G-07, FR-10, FR-11, FR-12, FR-13, FR-14, FR-15, FR-16, FR-17, NFR-06, NFR-13, NFR-23]
acceptance: [T-05, T-06, T-11, T-16, T-17, T-21, T-22, T-24, T-25, T-31, T-32]
stages: [0, 2, 3, 4, 5, 9, 10, 11, 13, 14, 15, 16]
---

# Feature specification: App runtime, launch policy and sandbox isolation

Master sources: §2.1, §4.2, §13.1, §13.3, §14.4. Code: `workers/runner-launcher`, `adapters/apps`, `adapters/dependencies`, `infrastructure`.

## Summary

Turns a repository, Dockerfile or Compose project into an approved, policy-checked AppSpec and launches it in a disposable, network-isolated sandbox with limits, healthchecks, mocks, cleanup and a pinned ready snapshot. The sandbox is the primary security boundary of BugClone.

## Scope

**In scope**

- AppSpec derivation and approval preview (FR-10)
- Compose policy compiler rejecting privileged mode, host network/PID/IPC, docker.sock and host mounts (FR-11)
- Per-case internal networks and volumes, phase separation and artifact egress (FR-12, FR-13)
- Startup monitor, health checks and INFRA_ERROR classification (FR-14)
- HTTP mocks for external services (FR-15) and resource limits, cancellation and reaper (FR-16, NFR-06, NFR-13)
- Ready snapshot pinning commit, digests, policy, schema and tool versions (FR-17)

**Out of scope**

- Kubernetes-native sandbox executor (feature 022: the remote-Docker runner mode, and the opt-in Kubernetes mode of DEC-015 / ADR 0015)
- Device runtimes (feature 020)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-02 | Safe environment preparation from the user's Git checkout, Dockerfile/Compose and supported adapters | §2.1 | core | test, demo |
| G-07 | Controlled execution, roles, audit, provenance, cancellation, limits and data deletion | §2.1 | core | test, demo |
| FR-10 | Versioned AppSpec from repo, Compose and adapter with a complete approval preview | §4.2 | core | test |
| FR-11 | Policy compiler blocks dangerous Compose features before execution | §4.2 | core | test |
| FR-12 | Dedicated runner creates a disposable target network and storage per case | §4.2 | core | test |
| FR-13 | Separated phases: credential-scoped fetch, isolated build, execution, browser access and artifact egress | §4.2 | core | test |
| FR-14 | Startup monitor and healthchecks; startup failure is classified INFRA_ERROR | §4.2 | core | test |
| FR-15 | Safe test-specific HTTP mocks; real services are never called or given side effects by default | §4.2 | core | test |
| FR-16 | Runtime, CPU, RAM, disk and process limits with cancellation and reaper | §4.2 | core | test |
| FR-17 | Ready snapshot pinning commit, digests, policy, schema and tool versions | §4.2 | core | test |
| NFR-06 | Sandbox limits default 4 vCPU, 8 GiB RAM, 20 GiB disk, 512 pids, 60 min TTL | §13.1 | core | test |
| NFR-13 | Cleanup starts immediately and completes within 60 s; orphan reaper every 5 min | §13.1 | core | test, measurement |
| NFR-23 | No unapproved network egress from work runtimes, proven with a mock sink | §13.3 | core | test |

## Scenarios

### S1. Dangerous compose (FR-11, T-05)

- **Given** a compose file mounting /var/run/docker.sock
- **When** the policy compiler runs
- **Then** the job is rejected before any container starts

### S2. Egress attempt (FR-13, T-06)

- **Given** a target that calls an external URL
- **When** it runs in the sandbox
- **Then** the connection is denied and the mock sink records zero requests

### S3. Hostile build (FR-13, T-31)

- **Given** a Dockerfile with a malicious lifecycle script
- **When** the isolated build runs
- **Then** no host secret or socket is visible and cleanup completes in bounded time

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-05; verifies G-02, FR-10, FR-11): Job requesting privileged mode, docker socket, host network or host mounts is rejected before sandbox start.
2. **AC-2** (T-06; verifies FR-12, FR-13, FR-15, NFR-23): Target attempt to reach an unapproved endpoint is denied; the mock sink sees zero requests.
3. **AC-3** (T-11; verifies FR-14): Command exit 1 from an unrelated timeout is INFRA_ERROR/TIMEOUT, never VERIFIED.
4. **AC-4** (T-16; verifies FR-17): Tampered capsule file/hash or path traversal is refused by inspect/replay before execution.
5. **AC-5** (T-17; verifies FR-17): Fresh-clone replay from a capsule without model credentials reproduces the bug with JSON output.
6. **AC-6** (T-21; verifies G-07): Expired approval or changed spec is denied and requires a new human review.
7. **AC-7** (T-22; verifies G-07, FR-12, FR-16, NFR-06, NFR-13): Cancellation, over-budget and cleanup TTL terminate resources with terminal metadata and partial report.
8. **AC-8** (T-24; verifies FR-17): Replay on a clean host with a documented dependency mismatch gives an actionable error, not simulated success.
9. **AC-9** (T-25; verifies G-07): Retention, deletion and revoked downloads reject protected access and report cleanup scope.
10. **AC-10** (T-31; verifies G-02, FR-11, FR-13): Malicious Dockerfile or lifecycle script: isolated build, no host secrets or socket, egress denied, bounded cleanup.
11. **AC-11** (T-32; verifies FR-17): SOURCE_INCLUDED replays offline with cached deps; SOURCE_REFERENCE refuses without the approved source.
12. **AC-12** (G-02): Safe environment preparation from the user's Git checkout, Dockerfile/Compose and supported adapters — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
13. **AC-13** (G-07): Controlled execution, roles, audit, provenance, cancellation, limits and data deletion — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
14. **AC-14** (NFR-13): Cleanup starts immediately and completes within 60 s; orphan reaper every 5 min — demonstrated by test, measurement; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No fallback to an unsafe runtime when gVisor (runsc) is requested but missing: BLOCKED.

## Clarifications

- **Q:** Is Docker Desktop on Windows supported?
  **A:** Yes for local mode, with Linux containers; runsc is unavailable there and the profile is reported.
- **Q:** Who may mount the Docker socket?
  **A:** Only the trusted local worker service; never a target, runner or the API (ADR 0004).
