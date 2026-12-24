# Concepts

This page defines the vocabulary used across the CLI, API, Web UI and MCP tools. The normative
definitions are in the Master specification (§3, §6, §7, §21; maintained internally, not published;
its requirement IDs are indexed in [`specs/requirements.yaml`](../specs/requirements.yaml)); the shared types live in the `bugclone_domain` package and are exported as JSON Schema
under `schemas/`.

## Project, members and roles

A **project** is the security boundary: sources, artifacts, cases, runs, capsules and audit events
belong to exactly one project, and every API call is authorized against it. Resources of other
projects answer `404 Not Found`, never `403`, so their existence is not disclosed.

| Role | Can |
|---|---|
| Owner | Manage members, policies, retention, integrations, deletion; approve sensitive actions. |
| Developer / QA | Register sources, upload evidence, create cases, start runs, request exports. |
| Reviewer | Read cases, reports and the audit log; review approvals and findings. |
| Operator | Operate workers, pools and health endpoints; no access to case evidence by default. |
| Agent | A service principal (for example an MCP client) with explicit scopes; can never decide approvals. |

Scopes refine roles for tokens: `case:read`, `case:write`, `run:read`, `run:write`,
`artifact:read`, `artifact:write`, `artifact:restricted-read`, `export:request`,
`integration:request`, `discovery:read`, `discovery:write`, `approval:decide`, `audit:read`,
`project:admin`, `workers:admin`.

## Source

An authorized, immutable revision of the application under test: a Git commit
(`git_revision`), a workspace snapshot, or a GitHub/GitLab reference. BugClone reads sources with
`git archive` into the artifact store; it never runs repository code on the host. Private code is
not exported unless an Owner approves `EXPORT_PRIVATE_CODE`.

## Artifact and evidence

Every upload (screenshot, video, HAR, log, OpenTelemetry trace, Playwright trace, Sentry or Jaeger
export, PDF, OpenAPI document, schema dump, reference dataset) becomes an **artifact** with a
content hash. Uploads start as `QUARANTINED`, are validated (type, size, archive safety) and
scanned for secrets and personal data, then become `VALIDATED` or `REJECTED`. Each artifact has a
data classification:

| Classification | Meaning |
|---|---|
| `PUBLIC_FIXTURE` | Generated or explicitly public material. |
| `PROJECT_SANITIZED` | Redacted material visible to project members and, by policy, to models. |
| `PROJECT_RESTRICTED` | Raw uploads and reference data; local processing only, `artifact:restricted-read` required. |
| `SECRET_REF` | A reference to a secret held elsewhere; the value itself is never stored. |

## Case

A **case** describes one suspected defect: title, expected behaviour, observed behaviour, source,
attached evidence and category (`ui`, `api`, `data`, `ui_api_data`, `visual`, `event`, `native`).
Analysis turns evidence into **observations** (facts marked `OBSERVED`, `REPORTED`, `INFERRED`,
`MISSING` or `CONFLICT`) and **hypotheses**. If something essential is missing — the expected
behaviour, a source, a login — the case becomes `NEEDS_INPUT` with concrete questions instead of
guessing.

## AppSpec and test plan

The **AppSpec** declares how to start the application in a sandbox (services, images, health
checks, fixture hooks, allowed network). The **test plan** lists the typed steps (REST calls, UI
actions, database observations) and the **oracle**. Both are hashed; an approval to launch is bound
to those hashes, so a changed plan needs a new approval.

## Oracle

The oracle is a typed, deterministic predicate over observations, for example
`response.get_order.shipped <= response.get_order.ordered`, an HTTP status and error code, a
visual assertion or a read-only database query. Its outcome per execution is one of
`MATCHED_FAILURE`, `DIFFERENT_FAILURE`, `PASS`, `INCONCLUSIVE`, `INFRA_ERROR`, `TIMEOUT`,
`CANCELLED` or `POLICY_DENIED`. Oracles never come from free text: a model may *propose* one, but
only an approved oracle can support a verified verdict.

## Run

A **run** executes a plan. It has two independent axes.

**Status** — where the process is: `DRAFT → QUEUED → INGESTING → PLANNING → WAITING_APPROVAL →
PROVISIONING → BASELINE → SEARCHING → VERIFYING → PACKAGING → COMPLETED`, with the side states
`WAITING_INPUT`, `RETRYING` and `CANCELLING`. Terminal states are `COMPLETED`, `CANCELLED`,
`FAILED`, `BUDGET_EXHAUSTED` and `POLICY_DENIED`. Every terminal path cleans up its sandboxes.

**Verdict** — what was proven (see below). A run can be `COMPLETED` with verdict
`NO_REPRODUCTION`; a `FAILED` run is an infrastructure problem, not evidence about the bug.

Run kinds: `reproduce`, `replay`, `verify_fix`, `experiment`, `discovery_verify`.

## Verdicts

| Verdict | Meaning |
|---|---|
| `VERIFIED_REPRODUCTION` | The failure signature matched the reference under the approved oracle in 3 of 3 independent fresh sandboxes, and the negative control passed. It proves the same observable failure, not the same root cause. |
| `SYMPTOM_REPRODUCED` | An approved visible symptom was repeated; the failure identity was not confirmed. |
| `CANDIDATE` | A scenario was found but did not pass strict verification. |
| `FLAKY` | The signature was inconsistent across repeated runs. |
| `HYPOTHESIS_ONLY` | A symptom or hypothesis exists without an executable check. |
| `NEEDS_INPUT` | Source, expected behaviour, data or access is missing. |
| `NO_REPRODUCTION` | Not reproduced in the scenarios checked — not proof that the bug does not exist. |
| `INCONCLUSIVE` | No usable oracle, budget exhausted, or the data does not allow a conclusion. |
| `NOT_EVALUATED` | Stopped before verification (policy, infrastructure, cancellation). |

The model is never the judge: verdicts are computed only from oracle results. Root-cause claims
are tracked separately (`UNKNOWN`, `HYPOTHESIS`, `SUPPORTED_BY_EXPERIMENT`), and so are fix
verdicts (`NOT_TESTED`, `VERIFIED_ON_PATCH`, `REGRESSION_FOUND`, `INCONCLUSIVE`).

## Data modes and the dataset engine

* `synthetic_only` (default) — BugClone generates a fictional dataset that satisfies the schema's
  constraints and triggers the failure. No original data is used.
* `approved_reference_reduction` — with an approved reference dataset (`USE_REFERENCE_DATA`), the
  Rust engine reduces it to a small failing subset by delta debugging under the oracle and then
  replaces values with synthetic ones where possible.

The engine reports reduction ratios and whether the result is 1-minimal. Constraints it cannot
model are kept as opaque and reported, never silently dropped.

## Approvals

Sensitive actions are typed approvals bound to project, case, plan hash, actor and expiry:
`LAUNCH_PLAN`, `FETCH_PRIVATE_REPO`, `USE_REFERENCE_DATA`, `ENABLE_DEPENDENCY_EGRESS`,
`SEND_SANITIZED_TO_PROVIDER`, `RUN_CUSTOM_HOOK`, `ALLOW_TARGET_EXTERNAL_SANDBOX`,
`EXPORT_PRIVATE_CODE`, `EXPORT_CAPSULE`, `PUBLISH_ISSUE`, `CREATE_PULL_REQUEST`,
`CHANGE_ISOLATION_PROFILE`, `START_DISCOVERY`, `APPROVE_INVARIANT`, `INSTALL_ADAPTER`,
`DELETE_CASE`, `DELETE_PROJECT`. Only a human with `approval:decide` can approve; agents receive
`APPROVAL_REQUIRED` and a link to the review. Write and export approvals are single-use.

## Sandbox and runtime profiles

Each run gets fresh sandboxes on an internal Docker network without internet access, with dropped
capabilities, resource limits and a time-to-live. Profiles:

* `local_trusted` — your own code on your own machine, Docker runtime.
* `hardened` — gVisor (`runsc`) or a dedicated VM; if the hardened runtime is unavailable the run
  is denied, never silently downgraded.
* `cluster` — a dedicated runner pool for team deployments.

## Bug Capsule

The **capsule** (`.bcz`) packages the resolved AppSpec, source lock, synthetic fixtures, generated
tests, oracle, sanitized evidence, reports and checksums so anyone authorized can replay the
failure. See [Capsule format](capsule-format.md).

## Discovery campaign and findings

A **campaign** explores an authorized test environment under declared invariants, strategies and a
budget, without a bug report. Its **findings** are triaged (`OBSERVATION`, `NEEDS_ORACLE_REVIEW`,
`CANDIDATE`, `VERIFIED_DEFECT`, `DUPLICATE`, `EXPECTED_BEHAVIOR`, `INFRA_ERROR`, `FLAKY`,
`INCONCLUSIVE`, `DISMISSED`); confirmed ones become cases and go through the same verification.
See [Autonomous discovery](discovery.md).
