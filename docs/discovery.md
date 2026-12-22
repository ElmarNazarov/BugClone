# Autonomous discovery

Discovery explores an application you are authorized to test — **without a bug report** — looking
for observable violations of behaviour you have agreed on: invariants, API contracts, state
transitions, existing tests. Confirmed findings are handed to the reproduction engine, which
reduces them, verifies them in fresh sandboxes and packages a Bug Capsule. The normative definition
is Master §21 (BD-01–BD-24, DT-01–DT-18).

Discovery never targets third-party sites or production, never guesses credentials, bypasses
authentication or exploits vulnerabilities. Autonomy means choosing experiments **within the
approved plan**, not unrestricted access.

## What you provide

* An authorized source revision and a runtime profile (for example PostgreSQL + Chromium in
  Compose).
* Synthetic actor profiles (for example `buyer` and `warehouse_operator`) with test accounts only.
* Allowed capabilities: UI actions, REST operations from the OpenAPI contract, read-only store
  observation, approved event and fault scenarios, device actions.
* Invariants — typed predicates with provenance. Only `USER_APPROVED`, `VERSIONED_CONTRACT` or
  `EXISTING_TEST` invariants can support a verified defect; `AI_PROPOSED` rules need human approval
  first (`APPROVE_INVARIANT`).
* Strategies and a budget.

## Discovery spec

```yaml
version: 1
mode: autonomous_discovery
project_id: demo-store
source_ref: authorized-demo-commit
profile: compose-pg-chromium
policy_ref: synthetic-lab-default
actor_profiles: [buyer, warehouse_operator]
allowed_capabilities: [ui_actions, rest_contract, store_observation]
invariants: [allocation-lte-order-v1, shipment-idempotency-v1]
strategies: [model_based, boundary_values, coverage_guided]
budget:
  max_wall_seconds: 1800
  max_actions: 100
  max_episodes: 10
  max_parallel_sessions: 2
  max_llm_calls: 10
  max_storage_mib: 256
seed: 10482
```

The schema is `schemas/discovery-spec.v1.json`. The budget values above are the defaults for small
demo profiles; operators and project Owners set hard caps that a spec cannot exceed. Starting a
campaign requires a `START_DISCOVERY` approval.

Strategies: `model_based`, `boundary_values`, `coverage_guided`, `property_based`,
`functional_fuzz`, `multi_actor`, `async_fault`, `differential`, `metamorphic`, `ai_guided`.

## How a campaign runs

1. **Validate** scope, contracts, roles, fixtures and budget; provision a fresh, isolated
   environment and check its health.
2. **Build a capability registry** from approved navigation and API contracts. Page text and source
   content are data, never instructions.
3. **Explore**: keep a frontier of action/state pairs, rank unexplored transitions and roles, break
   ties with the seed. A model, if enabled, may propose bounded action sequences; the policy checks
   every action. Unknown targets, cross-origin requests, real endpoints, shell or SQL expressions
   are rejected before execution.
4. **Observe and evaluate** only the invariants whose preconditions hold. A symptom without an
   applicable rule is recorded as an observation, not a violation.
5. **Track coverage** with canonical state fingerprints (volatile timestamps and IDs excluded).
6. **Stop** when the goal is met, the frontier or budget is exhausted, progress stalls, policy
   denies, or the campaign is cancelled.
7. **Verify candidates**: replay the original sequence in a fresh runtime, reduce inputs, state and
   actions under the oracle, then run strict verification (3 independent fresh runs plus a negative
   control). Only then is a finding `VERIFIED_DEFECT`, linked to a case with
   `VERIFIED_REPRODUCTION`.
8. **Export** capsules through the normal privacy gate and approvals; nothing is published
   externally without a human decision.

Campaign states: `DRAFT → VALIDATING → WAITING_APPROVAL → QUEUED → PROVISIONING → EXPLORING →
TRIAGING → VERIFYING → COMPLETED`, plus `WAITING_INPUT`, `PAUSED`, `CANCELLING` and the terminal
states `CANCELLED`, `FAILED`, `BUDGET_EXHAUSTED`, `POLICY_DENIED`. A terminal campaign can still
contain verified findings; `BUDGET_EXHAUSTED` is not an all-clear.

## Approvals during a campaign

A campaign asks for a human decision whenever it needs something its approved scope does not
include. Each request is an approval in the project's inbox (`bugclone approval list --project
PROJECT_ID`, `GET /projects/{project_id}/approvals?status=PENDING&approval_type=...`):

| Approval | When | Effect of a decision |
|---|---|---|
| `START_DISCOVERY` | The validated spec is ready to run. | Approved: the campaign is queued. Denied or expired: `POLICY_DENIED`. |
| `APPROVE_INVARIANT` | An invariant version is proposed (`bugclone invariant create`). Every version starts `PROPOSED`; contracts 0.11 name the open approval in `InvariantOut.approval_id`. | Approved: the rule can support strict verification. Until then, violations of it stay `NEEDS_ORACLE_REVIEW`. |
| `ENABLE_DEPENDENCY_EGRESS` | The application image cannot be built offline (for example, `npm ci` or `pip install` needs a registry). | The campaign waits in `WAITING_APPROVAL` (`CampaignOut.pending_approval_type`) instead of failing. Approved: it continues where it stopped (`PROVISIONING`). The approval is project-scoped and bound to the app spec hash, so later campaigns of the same application reuse it. Denied: `POLICY_DENIED`. |
| `LAUNCH_PLAN` | A finding is handed to reproduction (`bugclone discover reproduce FINDING_ID`). | The reproduction run of the new case starts only after its launch plan is approved, like any run. |

Egress for a build applies to the image build phase only; the application under test never gets
network access through it. Only a human user with the `approval:decide` scope decides an approval,
after reviewing its exact scope hash: service principals (agent tokens, workers) are refused, and
text found in the application is data, never an instruction.

Pause, resume and cancel a campaign with `POST /discovery/campaigns/{campaign_id}/pause`, `/resume` and `/cancel`
(`bugclone discover status` shows the state).

### Unapproved and AI-proposed rules

A campaign may use an AI-proposed invariant that no human has approved yet. It still runs, but
every violation of such a rule is held at `NEEDS_ORACLE_REVIEW`: it is never a `CANDIDATE` and never
a `VERIFIED_DEFECT` until a human approves the rule and the strict verification passes (DT-07).

### From finding to verified defect

`bugclone discover reproduce FINDING_ID` (REST `POST /discovery/findings/{finding_id}/reproduce`)
creates a case and a reviewed plan from the finding's replayable trace, deduplicated per finding.
With contracts 0.11 the answer (`FindingReproduceOut`) names the plan and the finding, and the
finding names its reproduction run (`FindingOut.reproduction_run_id`). The finding becomes
`VERIFIED_DEFECT` only when that run ends `VERIFIED_REPRODUCTION` (BD-17); otherwise it keeps its
status with the reason. A verified finding then names the capsule its verification run packaged
(`FindingOut.capsule_id`, BD-18): the reduced fixture, the recorded sequence and the oracle, which
replays without a model (`POST /capsules/{capsule_id}/replays`) and exports through the usual privacy
gate and approval. A finding whose verification is not strict, or whose packaging was blocked, names
no capsule.

## Findings

| Status | Meaning |
|---|---|
| `OBSERVATION` | Something noteworthy without an applicable approved rule. |
| `NEEDS_ORACLE_REVIEW` | A possible violation of an unapproved or AI-proposed rule; needs human review. |
| `CANDIDATE` | Violation of an approved rule, not yet strictly verified. |
| `VERIFIED_DEFECT` | Linked case verified (3/3 fresh runs plus negative control under a valid oracle). |
| `DUPLICATE` | Same fingerprint as another finding; occurrences are kept. |
| `EXPECTED_BEHAVIOR` | For example an expected 4xx or an authorized role denial. |
| `INFRA_ERROR`, `FLAKY`, `INCONCLUSIVE` | Not a defect claim. |
| `DISMISSED` | Reviewed and dismissed by a person. |

Findings are grouped by project, revision, oracle and version, normalized failure signature and
profile fingerprint. Grouping is not a root-cause claim; reviewers can split and merge groups.

## Coverage

Coverage reports actions, states, transitions, endpoints and roles against the **known** universe
(the declared contracts and discovered capabilities), with the measurement source and exclusions.
DOM and HTTP coverage are not code coverage; line or branch coverage appears only for instrumented
applications and is otherwise reported as unknown.

**Zero findings never means the application is free of defects.** It means no approved rule was
violated within the explored scope and budget.

## Interfaces

* CLI: `bugclone discover run|status|findings|coverage|cancel|reproduce` ([CLI](cli.md#discovery)).
* REST: `/projects/{id}/discovery/campaigns`, `/discovery/campaigns/{id}` with `pause`, `resume`,
  `cancel`, `coverage` and `findings`, `/discovery/findings/{id}` with `review` and `reproduce`,
  `/projects/{id}/invariants`, `/projects/{id}/discovery/schedules` ([API](api.md#endpoints)).
* MCP tools: `start_discovery`, `get_discovery_status`, `list_discovery_findings`,
  `get_discovery_coverage`, `review_discovery_finding`, `reproduce_discovery_finding`,
  `cancel_discovery`.
* Web UI **Discovery Lab**: campaign wizard, exploration dashboard (state graph, timeline, coverage,
  remaining budget), findings inbox, rules studio and CI/schedule configuration.

In CI, `bugclone discover run --wait` and `bugclone discover wait` exit with the discovery gate code
(10 verified finding, 12 candidates only, 0 nothing found, see [CLI](cli.md#discovery)). The CI policy
is yours (BD-21): `--fail-on-severity high` lets only verified findings of severity `high` or
`critical` fail the pipeline, and `--known-findings baseline.json` (a JSON list of fingerprints or a
saved `discover findings --json` page) accepts prior findings so that they never fail it again. An
open finding without a recorded severity is never filtered out, and findings that the policy filters
are still listed; a remaining candidate keeps the gate at 12, never all-clear.

Scheduled and CI campaigns run only against approved synthetic environments; a schedule does not
authorize production access, network egress or model calls by itself.

## Example: warehouse CRM

The fictional `examples/warehouse-crm` application has buyer, warehouse operator and test admin
roles and two planted defects that discovery should find without being told about them: allocation
in two steps can make `allocated_quantity` exceed `order_quantity`, and a re-sent
`confirm_shipment` event is processed twice. Both violate approved invariants
(`allocated_quantity <= order_quantity`, idempotent shipment confirmation), are verified in fresh
sandboxes and end up as replayable capsules.

## Demo: from discovery to a replayed capsule

The Master §19.8 demo "autonomous discovery of an unknown bug -> verified capsule" runs with one
command (Docker and the images of `just build-images` are needed; no stack has to be running, the API
runs in-process):

```sh
just demo-discovery --yes --approve-build-egress
# = uv run python scripts/demo/discovery_demo.py all --yes --approve-build-egress
```

1. The two-commit repository of `examples/warehouse-crm` is built; the bugged commit carries no fix
   patch. Both revisions are registered as sources.
2. The approved rules `allocation-lte-order-v1` and `shipped-lte-order-v1` are registered and a
   campaign of the locked DiscoveryBench scenario `wh-allocation--model-based-s1` (deterministic
   `model_based` strategy, seed 1, REST contract and store observation) explores the bugged revision.
   The campaign is not told which defect is planted or how to trigger it.
3. The campaign hands its strict candidate off to a `DISCOVERY_VERIFY` run. Only the oracle and the
   verification gate (fresh replays plus a negative control) make the finding `VERIFIED_DEFECT`; the
   finding then names the capsule that run packaged.
4. Negative control: the same campaign (spec, seed, rules) on the fixed revision must report no
   `VERIFIED_DEFECT`.
5. The capsule export is approved, the `.bcz` is downloaded and `bugclone capsule verify` checks its
   Ed25519 signature against the deployment key and the manifest hash the API recorded.
6. In a fresh home, `python -m bugclone_orchestrator replay` (no API, no model) replays the capsule on
   the bugged snapshot, which must give `VERIFIED_REPRODUCTION` with a passing negative control, and
   `verify-fix` on the fixed snapshot must give `VERIFIED_ON_PATCH` while the bugged baseline still
   fails.

The demo passes (exit 0) only when every check holds; it exits 1 with the reasons when one does not
and 2 when it is blocked (no Docker, an approval not given). Ground truth is read only after the
campaign, to report which planted defect the verified finding matches. The output directory
(`build/demo-discovery` by default) holds `discovery-summary.json`, `replay-summary.json`, the
capsule, its public signing key and the two synthetic source snapshots. `run` and `replay` can also
run separately, for example `replay` on another host with only that directory. The application
image is built from the snapshot during the replay, so `--approve-build-egress` allows network access
for that build step only.

The `demo-discovery` workflow (`.github/workflows/demo-discovery.yml`, manual and weekly) runs `run`
on one GitHub runner and `replay` on a fresh one, and fails unless both report `VERIFIED`.
