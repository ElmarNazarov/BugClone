# Stage 24 evidence: live Kubernetes profile, gVisor and N=20 on a 3-node kind cluster

**Report committed** 2026-12-22

**Who and where.** An automated agent ran the new workflow `.github/workflows/cluster-live.yml` on
GitHub-hosted `ubuntu-24.04` runners (4 vCPU, 16 GB RAM, kernels 7.0.0-1018-aws / 7.0.0-1020-azure).
The runs used the temporary branch `verify/cluster-live`, which added a `push` trigger to the
workflow; that branch was deleted afterwards and the trigger is not part of this change. This file
restates what ran and what it printed; it is not a maintainer review or approval. All data,
identities and keys are synthetic and generated per run. Raw results:
[data/stage-24-cluster-gvisor-2026-12-22.json](data/stage-24-cluster-gvisor-2026-12-22.json).

Scope: specs/022-team-scalable-deployment, Master stage 24 and §19.7 (cluster reference: 20
concurrent tasks on 3 nodes). Requirement IDs exercised: FP-26, FT-20, FT-21, FR-11, FR-13, FR-16,
NFR-05, NFR-06, TH-03.

## 1. Green runs

| Run | Head (verify branch) | gVisor/Docker job | kind job | Result |
|---|---|---|---|---|
| [51052113317](https://github.com/ElmarNazarov/BugClone/actions/runs/51052113317) | `e83ab25` | 8 passed, 1.7 min | 15 passed + demo, 15.4 min | success |
| [51055199731](https://github.com/ElmarNazarov/BugClone/actions/runs/51055199731) | `f51f07f` | 8 passed, 1.6 min | 15 passed + demo, 18.2 min | success |

`f51f07f` differs from `e83ab25` only in `docs/operator-guide.md`. The feature branch carries the
same tree minus the temporary trigger.

Pinned tools: kind v0.33.0, `kindest/node:v1.36.4@sha256:099e0493…`, kubectl v1.36.4, Helm v3.22.2
(all sha256-verified), gVisor release 20261214.0 (`gvisor.tar.bz2`, sha512-verified; `runsc`, the
containerd shim and the `gvisor-bin` sidecars come from that tarball and are checked again by
sha256 after `runsc install`).

## 2. Topology

* 3 kind nodes: control-plane (`bugclone.dev/pool=control`, control-plane taint removed) runs the
  Kubernetes control plane and the Helm-installed product; two workers (`pool=sandbox`, taint
  `bugclone.dev/sandbox=true:NoSchedule`) carry `runsc` for the `gvisor` RuntimeClass
  (`infrastructure/kind/`). Kubelet `podPidsLimit: 1024`. Swap is off on the runner (Kubernetes
  default; the runner has a 3 GiB swap file, see section 5.3).
* The product is installed with the repository chart (`infrastructure/kind/values-cluster-live.yaml`):
  API ×2, worker, web, MCP and the evaluation PostgreSQL on the control node, namespace labelled
  `restricted`. The worker drives the runner's own Docker daemon as the dedicated remote runner host
  over mutual TLS (`tcp://172.30.0.1:2376`, per-run CA; a plain TCP client is refused), with
  `runsc` registered there.
* The cluster sandbox profile is `bugclone_runner.KubernetesRunner` driven directly by
  `test_live_cluster.py` (the chart's worker does not use it, section 6).

Timings (run 51055199731): image build 269 s, cluster create 57 s, image load 101 s,
`helm install --wait --wait-for-jobs` 40 s.

## 3. Results

### 3.1 Product demo through the Helm install (both runs)

`scripts/demo/run_demo.py --case demo-api` against the chart's API (port-forward), with the
operator token minted inside an API pod and the worker's capsule public key as trust anchor:
verdict **VERIFIED_REPRODUCTION** (3/3 replays matched), negative control PASS, fix verdict
**VERIFIED_ON_PATCH**, capsule signature verified, offline replay VERIFIED_REPRODUCTION, dataset
reduced to 3 rows (ratio 0.0028). Total 108.32 s and 121.48 s; reproduce step
54.35 s and 63.4 s. The sandbox ran on the remote runner host
(`local_trusted` profile chosen by the demo).

### 3.2 Cluster profile (KubernetesRunner), runc and gVisor

Two tenants per runtime, each an api + PostgreSQL sandbox in its own namespace (provision
4.97 s runc, 17.51 s gVisor in run 51055199731).

| Check | runc | gVisor |
|---|---|---|
| Known defect / negative control through the oracle | MATCHED_FAILURE / PASS | MATCHED_FAILURE / PASS |
| Tenant databases separate | other tenant's table not visible | same |
| Hostile probe: other tenant's service and pod IP, Kubernetes API (ClusterIP and DNS name), every node's kubelet and apiserver, product API and PostgreSQL, runner Docker TLS port, 1.1.1.1:443, 8.8.8.8:53 | all **blocked** (timeout); only the own tenant DB reachable | same |
| Probe identity | uid 10002, CapEff 0, NoNewPrivs 1, no Docker socket, no service account token, no host markers, setuid and mount denied, unshare(userns) denied | same; kernel `4.19.0-gvisor` (Sentry) |
| Admission (server dry-run, PSA `baseline`) | hostPath docker.sock, hostPath /, privileged, hostNetwork, hostPID, SYS_ADMIN **rejected**; quota overrun rejected; compliant pod accepted | same |
| Placement | all sandbox pods on the two `pool=sandbox` workers, all product pods on the control node | same; pods carry RuntimeClass `gvisor` |
| Untolerated pod on the sandbox pool | Unschedulable: "1 node(s) didn't match Pod's node affinity/selector, 2 node(s) had untolerated taint(s)" | – |
| Memory: allocate 1 GiB against a 512 MiB limit | killed (exit 137) | sandbox killed (exit 128, WaitPID EOF) |
| Processes (podPidsLimit 1024) | threads stopped at 1020 ("can't start new thread") | 1088 guest threads started; node-side pod cgroup `pids.max` 1024, `pids.peak` 47 (section 5.2) |
| Cleanup | namespaces removed (≈16 s each) | ≈7–8 s each |

`test_kubernetes.py::test_live_cluster_round_trip` passed in both runs as well.

### 3.3 Twenty simultaneous tasks (§19.7)

`test_simultaneous_small_tasks_on_the_cluster`: 20 concurrent jobs, each provisioning its own
api-only sandbox (256 MiB, runc), reproducing the known defect through the oracle and cleaning up.

| Run | Tasks | MATCHED_FAILURE | Cleaned | Wall | Task time min / median / max | Max provision | Nodes |
|---|---|---|---|---|---|---|---|
| 51052113317 | 20 | 20 | 20 | 52.19 s | 36.23 / 47.82 / 52.03 s | 18.14 s | both workers |
| 51055199731 | 20 | 20 | 20 | 52.03 s | 33.94 / 46.47 / 51.97 s | 17.67 s | both workers |

No errors and no leftover namespaces. These are direct KubernetesRunner jobs, not 20 runs queued
through the product API (section 6).

### 3.4 Docker profiles on one runner host: `local_trusted` (runc) and `hardened` (runsc)

`test_live_gvisor_docker.py` with the real DockerRunner, two tenants per profile.

| Check | local_trusted | hardened |
|---|---|---|
| Runtime of every sandbox container | runc | **runsc**; not privileged, no bind mounts, no-new-privileges, no published ports |
| Oracle verdicts | MATCHED_FAILURE / PASS | MATCHED_FAILURE / PASS |
| Hostile probe: other tenant's IPs, a listener on the host gateway, the host's Docker TLS port, a container on the default bridge (positive control from the bridge reached both), 1.1.1.1:443, 8.8.8.8:53, DNS for example.com and host.docker.internal | all **blocked/failed**; own DB reachable | same; kernel `4.19.0-gvisor` |
| Memory 1 GiB vs 512 MiB | killed (SIGKILL) | sandbox killed (exit 128) |
| pids (limit 128 per service) | threads stopped at 125 | 192 guest threads; host cgroup `pids.max` 128, `pids.peak` 34 (section 5.2) |
| Provision | 5.25 s | 19.51 s |

## 4. Product defects found by the live runs and fixed (test first)

1. **Helm MCP server crash loop** (run 51024724278): `bugclone-mcp` refused plain HTTP to the
   in-cluster API service (exit 13) and `helm install --wait` timed out. The chart now sets
   `BUGCLONE_ALLOW_INSECURE_HTTP` for that ClusterIP hop; contract test
   `test_helm_mcp_server_accepts_its_rendered_environment` renders the chart and checks the config.
2. **Hardened profile unusable** (runs 51025055130, 51032546304): Docker's embedded DNS (127.0.0.11)
   does not work under `runsc`, every hardened sandbox was UNHEALTHY (`dns`). Hardened sandboxes now
   get their own /24 (`BUGCLONE_HARDENED_SUBNET_POOL`, default `10.213.0.0/16`), static addresses and
   `/etc/hosts` entries for targets, executor, probe and browser containers; fault proxies (DNS
   aliases) are refused there with a typed error (`test_hardened_dns.py`).
3. **Source builds from a Helm worker** (runs 51043622947, 51047841794): BuildKit fetches registry
   tokens on the client side, which the worker's NetworkPolicy blocks ("failed to fetch anonymous
   token … i/o timeout"). The runner now pulls missing `FROM` images through the daemon before the
   build (`test_build_base_images.py`); reproduced locally with a dead client proxy before the fix.
4. **First operator credential on a Helm install** (run 51032546304): the chart's migrate job only
   migrates, so there is no owner token. Documented in `docs/operator-guide.md` (`bootstrap` and
   `operator_token.py` inside one API pod) and used by the workflow; the chart itself is unchanged.
   (Follow-up, section 7: the chart now generates the first token into a Secret, and the migration
   job registers it.)

Workflow and test fixes on the way: the gVisor sidecars (`gvisor_sentry`) were missing on the kind
nodes; the worker's capsule key is created on first use, so the workflow creates it (same code
path) before the demo; the oracle operator `lte` → `le`, gVisor identity `4.19.0-gvisor` and the
pod label `app.kubernetes.io/name` were test bugs. All earlier runs and their causes are listed in
the raw data (`earlier_runs`).

## 5. Findings about gVisor that change what the limits mean

1. **Isolation holds under both runtimes**: every escape and egress target was blocked, admission
   denied every host-access variant, and the hardened containers really run on the Sentry.
2. **pids**: under `runsc` guest threads are Sentry tasks, not host tasks. `--pids-limit` (Docker)
   and `podPidsLimit` (kubelet) bound the sandbox's host tasks (peaks 34 and 47), so a tenant cannot
   exhaust host PIDs, but the guest thread count is bounded only by the memory limit (192 and 1088
   guest threads started). The tests assert the host cgroup and record the guest count.
3. **Memory and swap**: in run 51043622947 a gVisor pod allocated 1 GiB against its 512 MiB limit.
   Under `runsc` only the pod cgroup carries the limit (`memory.max` 536870912 on the pod slice,
   `max` on the sandbox scope) and the kubelet sets no `memory.swap.max` there (`max`), while the
   runner had a 3 GiB swap file. With swap off (the Kubernetes default) the sandbox is killed at the
   limit (both green runs). Operators must run gVisor sandbox nodes without swap (operator guide).
4. DNS from a cluster sandbox resolves external names through CoreDNS (`example.com` resolved);
   TCP egress is blocked, but DNS remains a low-bandwidth channel.

## 6. Not covered / remaining limits

* ~~The chart's worker does not use KubernetesRunner; the 20 tasks are not product API runs; no
  hardened product run through the API.~~ Addressed in section 7. The chart's Kubernetes mode is
  opt-in, and ADR 0015 / DEC-015 await maintainer confirmation; `remoteDocker` stays the default.
* Section 7 measured the 20 runs on one 4-vCPU VM. Run time is dominated by the worker-side dataset
  search under CPU contention. Per-project fairness and runs from several projects at once were not
  measured.
* The ValidatingAdmissionPolicy needs Kubernetes ≥ 1.30. Without it, the worker identity could bind
  the sandbox role in any namespace (documented; the chart enables the policy by default).
* The Kubernetes-mode worker image ships a linux/amd64 kubectl only.
* kind's storage is node-local (`ReadWriteOnce`); the shared artifact volume works only because all
  product pods are on one node. Multi-node product placement needs RWX storage or S3.
* §19.7 targets other than the 20-task cluster run (p95 ≤ 500 ms at 50 clients, lease recovery,
  RTO/RPO) were not measured here. Per-project fairness under load was not measured.
* The runner is a single VM: the "3 nodes" are containers sharing one kernel; kindnet enforced the
  NetworkPolicies in this setup, other CNIs must be verified with the same hostile probe.

## 7. Follow-up: 20 concurrent runs through the product API on the Kubernetes worker

The chart now has an opt-in Kubernetes sandbox mode (`worker.runner.mode=kubernetes`, ADR 0015 and
DEC-015, **proposed**: recorded by an automated agent, a maintainer confirms or reverts it). The
kind install of `cluster-live.yml` uses it:

* 2 workers × 10 concurrent runs.
* Sandboxes go to the two tainted `pool=sandbox` nodes. Hardened runs use the `gvisor` RuntimeClass.
* `local_trusted` (the demo) still uses the runner's Docker daemon over mutual TLS.
* The first operator token comes from the chart's generated Secret. The migration job registered its
  digest; the workflow masks it.

The runs used the temporary branch `verify/cluster-api` with a `push` trigger. That branch was
deleted afterwards, and the trigger is not part of the change. Raw data:
[data/stage-24-cluster-api-runs-2026-12-22.json](data/stage-24-cluster-api-runs-2026-12-22.json).

### 7.1 Green runs

| Run | Head (verify branch) | gVisor/Docker job | kind job | Result |
|---|---|---|---|---|
| [51079614227](https://github.com/ElmarNazarov/BugClone/actions/runs/51079614227) | `eff70d1` (on `bd3e615`) | success, 2.2 min | demo + identity probes + 20 API runs + hardened API run + 15 live tests, 22.1 min | success |
| [51084905290](https://github.com/ElmarNazarov/BugClone/actions/runs/51084905290) | `500b39a` (on `ca15d0c`) | success, 2.2 min | same, 22.4 min | success |

`500b39a` is the change rebased onto the newer main (PR #49), with the fixups squashed. The feature
branch carries the same tree minus the temporary trigger, plus this report.

### 7.2 Twenty concurrent reproduction runs (cluster profile, through the API)

`scripts/demo/cluster_api_runs.py` prepares one fictional project and case (`examples/demo-api`, bugged
revision, synthetic data). The API service uses a prebuilt image, because the cluster profile runs
prebuilt pinned images only. The project policy raises `max_concurrent_runs` to 20. All 20 runs of
the approved plan are submitted at once, each with `profile=cluster`.

| Run | Runs | VERIFIED_REPRODUCTION | Replays matched / negative control | Wall | Run time min / median / p95 / max | Queue max | Sandbox pods per node | Namespaces left |
|---|---|---|---|---|---|---|---|---|
| 51079614227 | 20 | **20** | 3/3 / PASS each | 402.97 s | 392.33 / 399.03 / 400.1 / 400.39 s | 0.87 s | worker 208, worker2 192 | 0 (after 9.3 s) |
| 51084905290 | 20 | **20** | 3/3 / PASS each | 406.05 s | 380.76 / 391.23 / 401.97 / 402.17 s | 0.9 s | worker 206, worker2 194 | 0 (after 6.1 s) |

* Every run had its own sandbox namespace, and its pods ran on both sandbox nodes. No sandbox pod
  ran on the control node.
* The RuntimeClass was the node default (runc).
* The pod counts are distinct pods seen by sampling every 2 s: service pods plus executor jobs.

Where the time goes (worker log, seconds, min / median / max over the 20 runs):

| Phase | 51079614227 | 51084905290 | Hardened run alone (51084905290) |
|---|---|---|---|
| PROVISIONING (namespace, role binding, deployments ready) | 13.8 / 25.6 / 30.4 | 10.5 / 26.3 / 34.9 | 7.5 |
| BASELINE | 17.2 / 22.1 / 25.1 | 16.7 / 22.9 / 27.6 | 4.5 |
| SEARCHING (candidate datasets) | 260.3 / 267.8 / 277.7 | 256.6 / 263.5 / 279.8 | 63.2 |
| VERIFYING (3 replays + negative control) | 75.3 / 82.9 / 90.3 | 61.1 / 77.1 / 82.9 | 15.7 |

Run times bunch at about 400 s. A single run takes about 90 s, and the dataset search dominates
under load. So in this setup the limit is the CPU of the 4-vCPU runner VM shared by all three nodes
and the two worker pods, not sandbox provisioning (about 26 s median). This is a §19.7 reference
point for this VM, not a capacity statement for real clusters.

### 7.3 Hardened (gVisor RuntimeClass) run through the API

One run of the same plan with `profile=hardened`. Its verdict was **VERIFIED_REPRODUCTION** (3/3
replays matched, negative control PASS) in both runs (94.36 s and
91.23 s). Every sandbox pod of the run had RuntimeClass `gvisor`; the workflow
fails otherwise. The pods ran on both sandbox nodes, and the namespace was removed afterwards.

### 7.4 Worker identity (server-side dry runs as `system:serviceaccount:bugclone:bugclone-worker`)

Both runs matched every expectation (`worker-identity.txt`):

* **Allowed:** creating namespaces, and creating a compliant sandbox namespace (`bc-*`, labelled
  with the worker's executor id, PSA `baseline`).
* **Denied by RBAC:**
  * secrets in the product namespace and in a foreign namespace (`get` was refused with
    Forbidden);
  * `pods/exec` in `kube-system`, nodes and ClusterRoleBindings;
  * binding `cluster-admin` in a namespace.
* **Denied by the ValidatingAdmissionPolicy:**
  * deleting a foreign namespace;
  * creating an unlabelled `bc-` namespace;
  * creating a sandbox namespace with PSA `privileged`;
  * binding the sandbox role in a foreign namespace.
* `kube-system` deletion was refused by the API server itself.

The product pods kept the restricted baseline; only the worker has an API token (projected, 1 h).

### 7.5 Product defects found by these runs and fixed (test first)

1. **The worker could not reach the API server** (runs 51069669242, 51073223086, 51076325483). kubectl
   uses its in-cluster configuration only when no flag changes the client defaults. The runner always
   passes `--request-timeout`, so kubectl tried `localhost:8080`. Interactive `kubectl exec … kubectl
   version` in the same pod worked. Now the worker writes an in-cluster kubeconfig that references the
   projected token and CA **by path** (never the token) and passes `--kubeconfig`
   (`test_in_cluster_kubeconfig_points_at_the_projected_token_by_path`).
2. **The failure reason hid the cause.** Runs failed with "Kubernetes cluster is not usable for
   sandboxes" and nothing more. The reason now names each blocked preflight check and its detail,
   including kubectl's error (`test_an_unusable_cluster_names_the_blocked_checks_in_the_run_failure`).

One driver bug: in run 51066378761 the driver started runs without a profile, so they used the
case's default `local_trusted`. The policy then denied them as an isolation downgrade from the
project's `cluster` default (`POLICY_DENIED`, as designed). The driver now requests the profile per
run. Note for operators: a case's `run_profile` defaults to `local_trusted`, not to the project's
default profile.
