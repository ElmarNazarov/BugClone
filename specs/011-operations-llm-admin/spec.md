---
feature: 011-operations-llm-admin
title: "Telemetry, model providers, budgets and worker administration"
status: in_progress
master_revision: 2.2-draft
task_prefix: OPS
requirements: [FR-44, FR-45, FR-46, NFR-05, NFR-14]
acceptance: [T-19, T-22, T-25, T-27]
stages: [3, 4, 8, 9, 11, 12, 13, 15, 16]
---

# Feature specification: Telemetry, model providers, budgets and worker administration

Master sources: §4.5, §13.1, §14.4. Code: `adapters/llm`, `apps/api`, `workers/orchestrator`, `infrastructure`.

## Summary

Provides OpenTelemetry telemetry without prompt contents or PII, model provider configuration with local mode and hard budgets, and worker health, quotas and fair scheduling.

## Scope

**In scope**

- OTel traces/metrics/logs with redaction, remote export opt-in (FR-44)
- LLM providers, local mode, budgets, no automatic external fallback (FR-45, NFR-14)
- Worker administration, health and quotas (FR-46, NFR-05)

**Out of scope**

- Team SLO dashboards and alerting runbooks (feature 022)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FR-44 | OpenTelemetry telemetry (opt-in remote) without prompt contents or raw PII by default | §4.5 | core | test |
| FR-45 | LLM provider configuration, local mode and per-case token/cost budgets without automatic external fallback | §4.5 | core | test |
| FR-46 | Worker administration, health/status and quotas | §4.5 | core | test |
| NFR-05 | Default concurrency of 2 runnable jobs with per-project quota and fairness | §13.1 | core | test |
| NFR-14 | Hard LLM call/token budgets; stop when the quota is reached, no automatic provider switch | §13.1 | core | test |

## Scenarios

### S1. Provider outage (FR-45, T-27)

- **Given** the configured provider is unavailable
- **When** analysis runs
- **Then** bounded retries end in a structured failure without switching to another provider

### S2. Budget (NFR-14, T-22)

- **Given** a case with a 100k token budget
- **When** the budget is reached
- **Then** the run stops with a partial report

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-19; verifies FR-44, FR-46): Process crash after candidate acceptance resumes from the receipt without duplicate records.
2. **AC-2** (T-22; verifies FR-44): Cancellation, over-budget and cleanup TTL terminate resources with terminal metadata and partial report.
3. **AC-3** (T-25; verifies FR-46): Retention, deletion and revoked downloads reject protected access and report cleanup scope.
4. **AC-4** (T-27; verifies FR-45, NFR-14): Slow/unparseable AI response or unavailable provider: bounded retries, structured failure, no external fallback.
5. **AC-5** (NFR-05): Default concurrency of 2 runnable jobs with per-project quota and fairness — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No telemetry leaves the host unless configured (`BUGCLONE_TELEMETRY=off|local`).

## Clarifications

- **Q:** Which dashboards ship?
  **A:** Grafana dashboards for runs, verdicts, durations, queue depth, worker health and sandbox count (infrastructure/grafana).
