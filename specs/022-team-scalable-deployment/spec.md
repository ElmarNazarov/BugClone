---
feature: 022-team-scalable-deployment
title: "Team security and scalable deployment"
status: implemented
master_revision: 2.2-draft
task_prefix: TEAM
requirements: [NFR-19, FP-25, FP-26, FP-27, FP-32]
acceptance: [FT-20, FT-21, FT-22, FT-23, FT-27]
stages: [15, 24, 28, 29]
---

# Feature specification: Team security and scalable deployment

Master sources: §13.2, §19.3, §19.7. Code: `apps/api`, `infrastructure`, `workers/orchestrator`, `workers/runner-launcher`.

## Summary

Delivers team mode: OIDC, RBAC and service principals, Helm-based cluster deployment with separate control-plane and runner pools, operational maturity (SLOs, backups, DR, upgrades, alerting) and data governance.

## Scope

**In scope**

- Team administration (FP-25)
- Helm chart with NetworkPolicies and restricted PodSecurity (FP-26)
- Operations: SLOs, backup/restore, alerting, capacity guide (FP-27, NFR-19)
- Data governance (FP-32)

**Out of scope**

- Managed SaaS offering

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| NFR-19 | Metadata backup RPO 24 h and restore RTO 2 h on the reference dataset | §13.2 | core | drill |
| FP-25 | Team administration: OIDC, RBAC, service principals, quotas, audit export, retention | §19.3 | full | test |
| FP-26 | Cluster execution with Helm charts and separate control-plane and runner pools | §19.3 | full | test |
| FP-27 | Operational maturity: SLOs, backups, disaster recovery, upgrades, alerting, capacity guide | §19.3 | full | drill, test |
| FP-32 | Data governance: field classification, masked views, download approval, structured deletion | §19.3 | full | test |

## Scenarios

### S1. Hostile tenant (FP-26, FT-20)

- **Given** two projects and a hostile sandbox fixture
- **When** both run in the cluster
- **Then** no data, network or runner control crosses projects

### S2. Restore drill (FP-27, FT-22)

- **Given** a team deployment
- **When** backup and restore are rehearsed
- **Then** measured RPO/RTO are recorded

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-20; verifies FP-25, FP-26): Two projects plus a hostile sandbox fixture: no cross-project data, network or runner control.
2. **AC-2** (FT-21; verifies FP-26, FP-27): Lost node/worker, API restart and queue overload: durable recovery without duplicate results.
3. **AC-3** (FT-22; verifies FP-27): Backup, restore and migration/rollback rehearsal with measured RPO/RTO.
4. **AC-4** (FT-23; verifies FP-25, FP-32): Retention, deletion, scoped credential revocation and audit export.
5. **AC-5** (FT-27; verifies FP-26): Compose/Helm installation, package digests and documented CI/CLI/MCP demo.
6. **AC-6** (NFR-19): Metadata backup RPO 24 h and restore RTO 2 h on the reference dataset — demonstrated by drill; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
7. **AC-7** (FP-27): Operational maturity: SLOs, backups, disaster recovery, upgrades, alerting, capacity guide — demonstrated by drill, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No privileged pods in the cluster. Sandboxes run on dedicated remote Docker runner hosts (default), or as namespaces on a dedicated node pool in the opt-in Kubernetes mode (DEC-015 and ADR 0015, proposed and awaiting maintainer confirmation).

## Clarifications

- **Q:** Kubernetes-native sandboxes?
  **A:** By default the chart's worker targets a dedicated runner host via DOCKER_HOST. `worker.runner.mode=kubernetes` runs cluster- and hardened-profile sandboxes through KubernetesRunner under a namespaced identity (DEC-015, ADR 0015, proposed; docs/operator-guide.md).
