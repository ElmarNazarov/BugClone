# 0015. Kubernetes sandbox mode for the Helm worker

* **Status:** proposed
* **Date:** 2026-12-22
* **Decision level:** D1 (security boundary, Master §20.7; supersedes the Kubernetes sentence of ADR 0004 and DEC-010 once confirmed)
* **Requirements:** FP-26, FR-11, FR-12, FR-13, FR-16, NFR-06, TH-02, TH-03, TH-08
* **Deciders:** recorded by an automated agent; a maintainer confirms or reverts it

## Context

Master FP-26 requires cluster execution, and §19 lists a Kubernetes execution profile. The runner
library has had a Kubernetes cluster profile (`KubernetesRunner`, one namespace per sandbox) since
feature 022, tested live on a 3-node kind cluster under runc and gVisor. The Helm chart did not use
it, though. ADR 0004, DEC-010 and the non-goal of spec 022 kept chart sandboxes on a remote Docker
runner host "until a native executor is approved". So the §19.7 targets (20 concurrent tasks on a
3-node cluster) could only be measured against the library, not through the product API.

The executor needs no privileged pods and no node Docker socket. It does need Kubernetes API rights:
creating namespaces, NetworkPolicies, quotas, Deployments, Jobs and Secrets. A plain ClusterRole
with those verbs would let the worker read every Secret in the cluster.

## Decision

The chart gets an opt-in `worker.runner.mode=kubernetes`. The default stays `remoteDocker`.

* The worker gets its own ServiceAccount, with a projected token that expires (default 1 h).
  `automountServiceAccountToken` stays false. All other pods keep no API token.
* Cluster-wide rights: namespaces (create, read, delete), RuntimeClass get, RoleBinding create, and
  `bind` on the single sandbox ClusterRole. Everything inside a sandbox namespace comes from a
  RoleBinding of that sandbox ClusterRole, which the worker creates together with the namespace.
* A ValidatingAdmissionPolicy (Kubernetes ≥ 1.30) limits that identity further:
  * only `bc-*` namespaces it labels as its own (`io.bugclone.managed=true`,
    `org.bugclone.executor_id=<release>-worker`), with Pod Security `baseline` or `restricted`;
  * no adopting or relabelling of existing namespaces;
  * RoleBindings only of the sandbox role to itself.
* Cluster- and hardened-profile sandboxes go to `KubernetesRunner`. Hardened means the configured
  gVisor RuntimeClass, and is refused without one (never a runc fallback). `local_trusted` keeps the
  Docker runner host, or is refused when none is configured.
* Sandbox pods are pinned to a dedicated, tainted node pool through `nodeSelector`/`tolerations`.
  A worker NetworkPolicy opens only the API server endpoints.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Keep remote Docker only | §19.7 targets and FP-26 cluster execution cannot be measured through the product. |
| A ClusterRole with all sandbox verbs | Reads and writes Secrets, pods/exec and Deployments in every namespace. |
| A controller/operator with a CRD | More code and a new public contract; no requirement needs it now. |
| Privileged pods or a node Docker socket | Breaks the restricted baseline (TH-03). |

## Consequences

* The worker identity can create namespaces. Without the admission policy (clusters < 1.30) it
  could also bind the sandbox role in any namespace. The policy is on by default, and operators are
  told to keep it on.
* Sandboxes share the cluster's kernel unless they use the hardened (gVisor) profile. A dedicated
  execution cluster or node pool is still recommended.
* The executor id of Kubernetes sandboxes is stable per release (`<release>-worker`), so any worker
  replica can reap the namespaces left by a crashed one.
* Spec 022 (non-goal and clarification), spec 004 (out of scope), DEC-010 and ADR 0004 point here.
  If a maintainer reverts this ADR, the chart change is reverted with it.

## Verification

* `tests/contract/test_infrastructure.py::test_helm_kubernetes_mode_*`, `…remote_docker_mode_has_no_kubernetes_api_access`
* `workers/runner-launcher/tests/test_kubernetes_worker.py`, `workers/orchestrator/tests/test_runner_wiring.py`
* `.github/workflows/cluster-live.yml`:
  * server-side dry-run probes of the worker identity;
  * N=20 concurrent API runs and one hardened API run;
  * evidence in `docs/evidence/stage-24-cluster-gvisor-2026-12-22.md`.
