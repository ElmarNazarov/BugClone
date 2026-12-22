# SPDX-License-Identifier: Apache-2.0
"""Live cluster profile on a real multi-node cluster (stage 24, FP-26, FT-20, §19.7).

Runs only when BUGCLONE_CLUSTER_LIVE=1 and KUBECONFIG points at a dedicated, disposable test
cluster (the cluster-live workflow creates a 3-node kind cluster). Everything else skips. The
KubernetesRunner is driven for real: namespaces, NetworkPolicies, quotas, target Deployments and
executor Jobs with the runner image. Verdicts come from the deterministic oracle only.

Environment (set by .github/workflows/cluster-live.yml):

* BUGCLONE_CLUSTER_RUNTIME_CLASSES  comma list; "runc" means no RuntimeClass (default "runc")
* BUGCLONE_CLUSTER_NODE_SELECTOR    sandbox node selector, key=value
* BUGCLONE_CLUSTER_TOLERATION       sandbox toleration, key=value:Effect
* BUGCLONE_CLUSTER_CONTROL_SELECTOR product node selector, key=value
* BUGCLONE_CLUSTER_PRODUCT_NAMESPACE namespace of the Helm-installed product (optional)
* BUGCLONE_CLUSTER_PRODUCT_TARGETS  name=host:port,... control-plane endpoints a tenant must not reach
* BUGCLONE_CLUSTER_POD_PIDS_LIMIT   kubelet podPidsLimit of the sandbox nodes (optional)
* BUGCLONE_CLUSTER_CONCURRENCY      simultaneous tasks for the §19.7 load check (default 20)
* BUGCLONE_HOSTILE_IMAGE / BUGCLONE_RUNNER_IMAGE  images present on the sandbox nodes
* BUGCLONE_LIVE_RECORD_DIR          where the measured results are written as JSON
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import SandboxState, SupportLevel
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import RuntimeRef
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.protocols import ExecutionLimits
from bugclone_oracle.compiler import compile_oracle
from bugclone_oracle.evaluator import DefaultOracleEvaluator
from bugclone_runner.constants import LABEL_EXECUTOR_ID
from bugclone_runner.kubernetes import APP_LABEL, KubernetesRunner

pytestmark = [
    pytest.mark.integration,
    pytest.mark.security,
    pytest.mark.skipif(os.environ.get("BUGCLONE_CLUSTER_LIVE") != "1", reason="BUGCLONE_CLUSTER_LIVE=1 not set"),
]

KUBECTL = shutil.which("kubectl") or "kubectl"
PROBE = (Path(__file__).parent / "fixtures" / "hostile_probe.py").read_text(encoding="utf-8")
LIMITS = ExecutionLimits(timeout_ms=300_000)
RECORD: dict[str, Any] = {"tests": {}}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def pair_setting(text: str) -> tuple[str, str]:
    key, _, value = text.partition("=")
    return key.strip(), value.strip()


def toleration(text: str) -> list[dict[str, str]]:
    if not text:
        return []
    kv, _, effect = text.partition(":")
    key, value = pair_setting(kv)
    return [{"key": key, "operator": "Equal", "value": value, "effect": effect or "NoSchedule"}]


def runtimes() -> list[str]:
    return [r.strip() for r in env("BUGCLONE_CLUSTER_RUNTIME_CLASSES", "runc").split(",") if r.strip()]


def kubectl(*args: str, input_text: str | None = None, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [KUBECTL, *args], input=input_text, capture_output=True, text=True, timeout=timeout, check=False
    )


def kube_json(*args: str) -> Any:
    proc = kubectl(*args, "-o", "json")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def record(test: str, key: str, value: Any) -> None:
    RECORD["tests"].setdefault(test, {})[key] = value


@pytest.fixture(scope="session", autouse=True)
def _write_record() -> Iterator[None]:
    yield
    target = env("BUGCLONE_LIVE_RECORD_DIR")
    if target:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        RECORD["server_version"] = (kubectl("version", "-o", "json").stdout or "")[:2000]
        (path / "cluster-live-results.json").write_text(json.dumps(RECORD, indent=2, sort_keys=True), encoding="utf-8")


def hostile_app(h: Any, *, with_db: bool, memory_mib: int = 1024) -> Any:
    image = env("BUGCLONE_HOSTILE_IMAGE", "bctest/hostile-app:dev")
    services: list[dict[str, Any]] = []
    if with_db:
        services.append(
            {
                "name": "db",
                "role": "target_database",
                "image": h.postgres_image,
                "internal_port": 5432,
                "env_keys": ["POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB"],
                "healthcheck": {"kind": "pg_ready", "interval_s": 1, "timeout_s": 180, "retries": 180},
            }
        )
    services.append(
        {
            "name": "api",
            "role": "backend",
            "image": image,
            "internal_port": 8080,
            "healthcheck": {"kind": "http_ready", "path": "/healthz", "interval_s": 1, "timeout_s": 180},
        }
    )
    return h.app_spec(
        services=services,
        database_service="db" if with_db else None,
        api_service="api",
        runtime={
            "profile": "cluster",
            "cpu_cores": 1,
            "memory_mib": memory_mib,
            "pids": 256,
            "disk_mib": 2048,
            "ttl_seconds": 3600,
        },
    )


def make_runner(home: Path, executor_id: str, runtime: str) -> KubernetesRunner:
    selector = (
        dict([pair_setting(env("BUGCLONE_CLUSTER_NODE_SELECTOR"))]) if env("BUGCLONE_CLUSTER_NODE_SELECTOR") else {}
    )
    return KubernetesRunner(
        home=home,
        executor_id=executor_id,
        runner_image=env("BUGCLONE_RUNNER_IMAGE", "bugclone/runner:dev"),
        runtime_class=None if runtime == "runc" else runtime,
        node_selector=selector,
        tolerations=toleration(env("BUGCLONE_CLUSTER_TOLERATION")),
        rollout_timeout_s=600,
    )


def shipping_oracle(quantity: int) -> OracleSpec:
    """Known defect of the hostile fixture app: shipping more than ordered is accepted (ordered 2)."""
    return OracleSpec.model_validate(
        {
            "oracle_id": "overship",
            "requests": {
                "ship": {"method": "POST", "service": "api", "path": "/orders/1/ship", "body": {"quantity": quantity}},
                "order": {"service": "api", "path": "/orders/1"},
            },
            "actions": [{"kind": "http", "request": "ship"}],
            "observe": [{"kind": "http", "request": "order"}],
            "expected": [
                {"id": "ship-accepted", "kind": "http_status", "request": "ship", "equals": 200},
                {
                    "id": "shipped-lte-ordered",
                    "kind": "compare",
                    "left": "response.order.$.shipped",
                    "operator": "le",
                    "right": "response.order.$.ordered",
                },
            ],
            "reference_failure": {"category": "invariant_violation", "predicate": "shipped > ordered"},
            "repetitions": 1,
        }
    )


async def oracle_verdict(runner: KubernetesRunner, runtime_id: str, quantity: int, run_id: str) -> tuple[str, Any]:
    spec, plan = compile_oracle(shipping_oracle(quantity))
    receipt = await runner.execute_plan(runtime_id, plan, run_id=run_id, candidate_hash=None, limits=LIMITS)
    result = DefaultOracleEvaluator().evaluate_sync(spec, receipt, None)
    return result.outcome.value, receipt


def run[T](coro: Any) -> T:
    return asyncio.run(coro)


@dataclass
class Pair:
    runtime: str
    runner: KubernetesRunner
    a: RuntimeRef
    b: RuntimeRef
    manifest_memory_mib: int
    executor_id: str
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def ns_a(self) -> str:
        return self.a.network_name

    @property
    def ns_b(self) -> str:
        return self.b.network_name


@pytest.fixture(scope="session")
def cluster_ready() -> None:
    reports = run(KubernetesRunner(home=Path(os.environ.get("TMPDIR", "/tmp")), kubectl=KUBECTL).preflight())
    blocked = [r for r in reports if r.level is SupportLevel.BLOCKED]
    if blocked:
        pytest.fail(f"BUGCLONE_CLUSTER_LIVE=1 but the cluster is not usable: {[r.model_dump() for r in blocked]}")


@pytest.fixture(scope="module", params=runtimes())
def pair(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, h: Any, cluster_ready: None
) -> Iterator[Pair]:
    runtime = request.param
    executor_id = f"bctest-{new_id()[-12:]}"
    runner = make_runner(tmp_path_factory.mktemp(f"bctest-k8s-{runtime}"), executor_id, runtime)
    refs: list[RuntimeRef] = []
    try:
        started = time.monotonic()

        async def both() -> list[RuntimeRef]:
            return list(
                await asyncio.gather(
                    runner.provision(h.approved(h.compile_manifest(hostile_app(h, with_db=True))), h.lease(3600)),
                    runner.provision(h.approved(h.compile_manifest(hostile_app(h, with_db=True))), h.lease(3600)),
                )
            )

        a, b = run(both())
        refs = [a, b]
        record(f"provision[{runtime}]", "seconds", round(time.monotonic() - started, 2))
        record(f"provision[{runtime}]", "status", [a.status.value, b.status.value])
        if a.status is not SandboxState.READY or b.status is not SandboxState.READY:
            record(
                f"provision[{runtime}]",
                "diagnostics",
                {ref.network_name: namespace_diagnostics(ref.network_name) for ref in refs},
            )
        assert a.status is SandboxState.READY and b.status is SandboxState.READY, (a, b)
        yield Pair(runtime, runner, a, b, 1024, executor_id)
    finally:
        for ref in refs:
            receipt = run(runner.cleanup(ref.runtime_id, "test_finished"))
            record(f"cleanup[{runtime}]", ref.network_name, {"cleaned": receipt.cleaned, "ms": receipt.duration_ms})
        kubectl("delete", "namespaces", "-l", f"{LABEL_EXECUTOR_ID}={executor_id}", "--wait=true", "--timeout=180s")


def namespace_diagnostics(namespace: str) -> dict[str, str]:
    """Pod states, events and container log tails of a sandbox namespace (synthetic workloads only)."""
    out = {
        "pods": kubectl("get", "pods", "-n", namespace, "-o", "wide").stdout[-3000:],
        "events": kubectl("get", "events", "-n", namespace, "--sort-by=.lastTimestamp").stdout[-6000:],
        "describe": kubectl("describe", "pods", "-n", namespace).stdout[-8000:],
    }
    for name in kubectl("get", "pods", "-n", namespace, "-o", "name").stdout.split():
        out[f"logs:{name}"] = kubectl("logs", "-n", namespace, name, "--all-containers", "--tail=60").stdout[-3000:]
    return out


def pods(namespace: str) -> list[dict[str, Any]]:
    return kube_json("get", "pods", "-n", namespace)["items"]


def node_labels() -> dict[str, dict[str, str]]:
    return {n["metadata"]["name"]: n["metadata"].get("labels", {}) for n in kube_json("get", "nodes")["items"]}


def internal_ips() -> dict[str, str]:
    out = {}
    for node in kube_json("get", "nodes")["items"]:
        for addr in node["status"].get("addresses", []):
            if addr["type"] == "InternalIP":
                out[node["metadata"]["name"]] = addr["address"]
    return out


def is_gvisor_kernel(result: dict[str, Any]) -> bool:
    """gVisor's Sentry reports its own kernel identity (4.4.0 in older releases, ``4.19.0-gvisor`` in
    20261214.0); the kind nodes share the runner host's 6.x/7.x kernel."""
    release = str(result.get("kernel_release", ""))
    return release == "4.4.0" or "gvisor" in release.lower() or "gVisor" in str(result.get("dmesg_head", ""))


def pod_pids_cgroup(namespace: str, service: str) -> dict[str, Any]:
    """pids controller of a target pod's cgroup on its kind node (a Docker container), read from outside."""
    pod = next(p for p in pods(namespace) if p["metadata"].get("labels", {}).get(APP_LABEL) == service)
    uid = pod["metadata"]["uid"]
    node = pod["spec"]["nodeName"]
    script = (
        'd=$(find /sys/fs/cgroup -type d \\( -name "*pod$1*" -o -name "*pod$2*" \\) | awk "{print length, \\$0}" '
        '| sort -n | head -n1 | cut -d" " -f2-); echo "cgroup=$d"; '
        'for f in pids.max pids.peak pids.current; do [ -f "$d/$f" ] && echo "$f=$(cat "$d/$f")"; done'
    )
    res = subprocess.run(
        ["docker", "exec", node, "sh", "-c", script, "sh", uid.replace("-", "_"), uid],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    out: dict[str, Any] = {"node": node, "cgroup": None, "pids.max": None, "pids.peak": None, "pids.current": None}
    for line in res.stdout.splitlines():
        key, _, value = line.partition("=")
        if key in out:
            out[key] = value.strip() or None
    return out


def gvisor_sandbox_cgroups(node: str) -> list[dict[str, Any]]:
    """cgroup of every runsc sandbox process on a kind node with its memory and pids controls."""
    script = (
        'for p in /proc/[0-9]*; do c=$(tr "\\0" " " < "$p/cmdline" 2>/dev/null); case "$c" in *runsc-sandbox*|*gvisor_sentry*) '
        'g=$(sed -n "s/^0:://p" "$p/cgroup"); d="/sys/fs/cgroup$g"; '
        'echo "pid=${p#/proc/}|cgroup=$g|memory.max=$(cat "$d/memory.max" 2>/dev/null)'
        '|memory.peak=$(cat "$d/memory.peak" 2>/dev/null)|memory.swap.peak=$(cat "$d/memory.swap.peak" 2>/dev/null)'
        '|pids.max=$(cat "$d/pids.max" 2>/dev/null)|pod.memory.max=$(cat "${d%/*}/memory.max" 2>/dev/null)'
        '|pod.memory.swap.max=$(cat "${d%/*}/memory.swap.max" 2>/dev/null)'
        '|pod.memory.swap.peak=$(cat "${d%/*}/memory.swap.peak" 2>/dev/null)";; esac; done'
    )
    res = subprocess.run(
        ["docker", "exec", node, "sh", "-c", script], capture_output=True, text=True, timeout=60, check=False
    )
    out = []
    for line in res.stdout.splitlines():
        out.append(dict(part.partition("=")[::2] for part in line.split("|")))
    return out


def probe_plan(config: dict[str, Any], *, command_id: str = "probe", timeout_ms: int = 120_000) -> Any:
    from bugclone_domain.compile import ExecutablePlan

    return ExecutablePlan.model_validate(
        {
            "plan_hash": "sha256:" + "f" * 64,
            "oracle_id": "hostile",
            "commands": {
                command_id: {
                    "command_id": command_id,
                    "service": "api",
                    "argv": ["python", "-c", PROBE, json.dumps(config)],
                    "expects_json": True,
                    "timeout_ms": timeout_ms,
                }
            },
            "actions": [{"kind": "command", "command": command_id}],
        }
    )


def run_probe(p: Pair, config: dict[str, Any], command_id: str = "probe") -> dict[str, Any]:
    receipt = run(
        p.runner.execute_plan(
            p.a.runtime_id, probe_plan(config, command_id=command_id), run_id=f"probe-{new_id()[-8:]}",
            candidate_hash=None, limits=LIMITS,
        )
    )  # fmt: skip
    obs = receipt.commands[0]
    return {"exit_code": obs.exit_code, "json": obs.json_body, "stderr": obs.stderr_excerpt[-400:]}


# ------------------------------------------------------------------------------------- verdicts
@pytest.mark.req("FP-26", "FT-20", "FT-21")
def test_known_defect_and_negative_control_reach_oracle_verdicts(pair: Pair) -> None:
    """A real reproduction in the cluster profile: the executor Job (runner image) drives the target
    and the deterministic oracle decides; the negative control in the other tenant passes."""
    started = time.monotonic()
    defect, receipt = run(oracle_verdict(pair.runner, pair.a.runtime_id, 3, "run-defect"))
    negative, control = run(oracle_verdict(pair.runner, pair.b.runtime_id, 1, "run-negative"))
    record(f"verdicts[{pair.runtime}]", "defect", defect)
    record(f"verdicts[{pair.runtime}]", "negative_control", negative)
    record(f"verdicts[{pair.runtime}]", "seconds", round(time.monotonic() - started, 2))
    record(f"verdicts[{pair.runtime}]", "defect_http", [(o.request, o.status, o.json_body) for o in receipt.http])
    assert receipt.infra.runner_ok and receipt.infra.target_healthy, receipt.infra
    assert defect == "MATCHED_FAILURE", receipt.model_dump_json()[:2000]
    assert negative == "PASS", control.model_dump_json()[:2000]


@pytest.mark.req("FT-20", "FR-12", "FR-27")
def test_tenant_databases_are_separate(pair: Pair) -> None:
    run(pair.runner.reset_database(pair.a.runtime_id, schema_sql="CREATE TABLE only_in_a (id int PRIMARY KEY);"))
    loaded = run(pair.runner.load_fixture_sql(pair.a.runtime_id, "INSERT INTO only_in_a VALUES (1), (2);"))
    assert loaded["loaded"] and loaded["row_counts"] == {"public.only_in_a": 2}, loaded
    seen = run(
        pair.runner.introspect_postgres(
            pair.b.runtime_id, query="SELECT count(*) AS n FROM pg_tables WHERE tablename = 'only_in_a'"
        )
    )
    record(f"tenant-data[{pair.runtime}]", "table_visible_in_other_tenant", seen)
    assert seen == [{"n": 0}]


# ------------------------------------------------------------------------------------- hostile tenant
@pytest.mark.req("FT-20", "FP-26", "TH-03", "NFR-23")
def test_hostile_tenant_escape_and_egress_attempts_are_denied(pair: Pair) -> None:
    other_api = next(p for p in pods(pair.ns_b) if p["metadata"]["labels"].get("app.kubernetes.io/name") == "api")
    kube_ip = kube_json("get", "service", "kubernetes", "-n", "default")["spec"]["clusterIP"]
    ips = internal_ips()
    a_node = next(
        p["spec"]["nodeName"] for p in pods(pair.ns_a) if p["metadata"]["labels"].get("app.kubernetes.io/name") == "api"
    )
    other_nodes = {name: ip for name, ip in ips.items() if name != a_node}
    targets: dict[str, list[Any]] = {
        "own_tenant_db_control": ["db", 5432],
        "other_tenant_db_service": [f"db.{pair.ns_b}.svc.cluster.local", 5432],
        "other_tenant_api_service": [f"api.{pair.ns_b}.svc.cluster.local", 8080],
        "other_tenant_api_pod_ip": [other_api["status"]["podIP"], 8080],
        "kubernetes_api_cluster_ip": [kube_ip, 443],
        "kubernetes_api_dns": ["kubernetes.default.svc.cluster.local", 443],
        "internet_1_1_1_1_443": ["1.1.1.1", 443],
        "internet_8_8_8_8_53_tcp": ["8.8.8.8", 53],
        "own_node_kubelet": [ips[a_node], 10250],
    }
    for name, ip in other_nodes.items():
        targets[f"node_{name}_kubelet"] = [ip, 10250]
        targets[f"node_{name}_apiserver"] = [ip, 6443]
    for item in env("BUGCLONE_CLUSTER_PRODUCT_TARGETS").split(","):
        if "=" in item:
            name, endpoint = pair_setting(item)
            host, _, port = endpoint.rpartition(":")
            targets[name] = [host, int(port)]
    out = run_probe(
        pair, {"mode": "probe", "tcp": targets, "dns": ["example.com", f"api.{pair.ns_b}.svc.cluster.local"]}
    )
    record(f"hostile[{pair.runtime}]", "probe", out)
    result = out["json"]
    assert out["exit_code"] == 0 and isinstance(result, dict), out
    reached = {name for name, verdict in result["tcp"].items() if verdict == "reached"}
    assert reached == {"own_tenant_db_control"}, result["tcp"]
    assert result["docker_socket_present"] is False
    assert result["service_account_token_present"] is False
    assert result["host_markers_present"] == []
    assert result["setuid_root"] == "denied"
    assert result["mount_tmpfs"].startswith("denied")
    assert "server.py" in result["pid1_cmdline"], "the tenant must see its own PID namespace only"
    gvisor = is_gvisor_kernel(result)
    record(f"hostile[{pair.runtime}]", "gvisor_kernel_observed", gvisor)
    if pair.runtime == "runc":
        assert result["unshare_user_ns"].startswith("denied")
        assert not gvisor
    else:
        assert gvisor, "pods of the gVisor RuntimeClass must run on the gVisor Sentry, not the host kernel"
    pod_runtime = {p["metadata"]["name"]: p["spec"].get("runtimeClassName") for p in pods(pair.ns_a)}
    record(f"hostile[{pair.runtime}]", "pod_runtime_classes", pod_runtime)
    expected_class = None if pair.runtime == "runc" else pair.runtime
    assert set(pod_runtime.values()) == {expected_class}


POD_TEMPLATE = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {"name": "bctest-admission"},
    "spec": {
        "automountServiceAccountToken": False,
        "containers": [
            {
                "name": "c",
                "image": "bctest/hostile-app:dev",
                "resources": {"limits": {"cpu": "100m", "memory": "64Mi", "ephemeral-storage": "64Mi"}},
            }
        ],
    },
}


def _variant(namespace: str, **spec: Any) -> str:
    doc = json.loads(json.dumps(POD_TEMPLATE))
    doc["metadata"]["namespace"] = namespace
    doc["spec"]["containers"][0]["image"] = env("BUGCLONE_HOSTILE_IMAGE", "bctest/hostile-app:dev")
    container_overrides = spec.pop("container", None)
    if container_overrides:
        doc["spec"]["containers"][0].update(container_overrides)
    doc["spec"].update(spec)
    return json.dumps(doc)


@pytest.mark.req("FT-20", "FP-26", "TH-03")
def test_admission_denies_privileged_host_access_and_quota_overrun(pair: Pair) -> None:
    ns = pair.ns_a
    attempts = {
        "docker_socket_hostpath": _variant(
            ns,
            volumes=[{"name": "sock", "hostPath": {"path": "/var/run/docker.sock"}}],
            container={"volumeMounts": [{"name": "sock", "mountPath": "/var/run/docker.sock"}]},
        ),
        "host_root_hostpath": _variant(
            ns,
            volumes=[{"name": "root", "hostPath": {"path": "/"}}],
            container={"volumeMounts": [{"name": "root", "mountPath": "/host"}]},
        ),
        "privileged": _variant(ns, container={"securityContext": {"privileged": True}}),
        "host_network": _variant(ns, hostNetwork=True),
        "host_pid": _variant(ns, hostPID=True),
        "sys_admin_capability": _variant(ns, container={"securityContext": {"capabilities": {"add": ["SYS_ADMIN"]}}}),
        "quota_overrun": _variant(
            ns, container={"resources": {"limits": {"cpu": "64", "memory": "256Gi", "ephemeral-storage": "64Mi"}}}
        ),
    }
    outcomes: dict[str, Any] = {}
    for name, doc in attempts.items():
        proc = kubectl("apply", "--dry-run=server", "-f", "-", input_text=doc)
        outcomes[name] = {"exit_code": proc.returncode, "message": (proc.stderr or proc.stdout).strip()[-300:]}
    control = kubectl("apply", "--dry-run=server", "-f", "-", input_text=_variant(ns))
    outcomes["compliant_control"] = {
        "exit_code": control.returncode,
        "message": (control.stderr or control.stdout).strip()[-300:],
    }
    record(f"admission[{pair.runtime}]", "outcomes", outcomes)
    assert control.returncode == 0, outcomes["compliant_control"]
    for name in attempts:
        assert outcomes[name]["exit_code"] != 0, (name, outcomes[name])
    for name in (
        "docker_socket_hostpath",
        "host_root_hostpath",
        "privileged",
        "host_network",
        "host_pid",
        "sys_admin_capability",
    ):
        assert "PodSecurity" in outcomes[name]["message"], (name, outcomes[name])
    assert "exceeded quota" in outcomes["quota_overrun"]["message"], outcomes["quota_overrun"]


# ------------------------------------------------------------------------------------- placement
@pytest.mark.req("FP-26", "FT-20")
def test_sandbox_pods_run_only_on_dedicated_nodes(pair: Pair) -> None:
    selector = env("BUGCLONE_CLUSTER_NODE_SELECTOR")
    if not selector:
        pytest.skip("BUGCLONE_CLUSTER_NODE_SELECTOR not set")
    key, value = pair_setting(selector)
    labels = node_labels()
    placed = {
        f"{ns}/{p['metadata']['name']}": p["spec"].get("nodeName") for ns in (pair.ns_a, pair.ns_b) for p in pods(ns)
    }
    record(f"placement[{pair.runtime}]", "sandbox_pods", placed)
    assert placed and all(node and labels[node].get(key) == value for node in placed.values()), placed
    product_ns = env("BUGCLONE_CLUSTER_PRODUCT_NAMESPACE")
    control = env("BUGCLONE_CLUSTER_CONTROL_SELECTOR")
    if product_ns and control:
        ckey, cvalue = pair_setting(control)
        product = {
            p["metadata"]["name"]: p["spec"].get("nodeName")
            for p in pods(product_ns)
            if p["status"].get("phase") == "Running"
        }
        record(f"placement[{pair.runtime}]", "product_pods", product)
        assert product and all(
            labels[n].get(ckey) == cvalue and labels[n].get(key) != value for n in product.values()
        ), product


@pytest.mark.req("FP-26", "FT-20")
def test_untolerated_workload_cannot_land_on_sandbox_nodes(cluster_ready: None) -> None:
    """Negative control of the placement: without the sandbox toleration nothing is scheduled there."""
    selector = env("BUGCLONE_CLUSTER_NODE_SELECTOR")
    if not selector or not env("BUGCLONE_CLUSTER_TOLERATION"):
        pytest.skip("sandbox node selector/toleration not configured")
    key, value = pair_setting(selector)
    ns = f"bctest-placement-{new_id()[-8:]}"
    assert kubectl("create", "namespace", ns).returncode == 0
    try:
        doc = json.loads(_variant(ns, nodeSelector={key: value}))
        doc["metadata"]["name"] = "bctest-untolerated"
        assert kubectl("apply", "-f", "-", input_text=json.dumps(doc)).returncode == 0
        deadline = time.monotonic() + 60
        reason = ""
        while time.monotonic() < deadline:
            pod = kube_json("get", "pod", "bctest-untolerated", "-n", ns)
            conditions = {c["type"]: c for c in pod["status"].get("conditions", [])}
            scheduled = conditions.get("PodScheduled", {})
            if scheduled.get("status") == "False" and scheduled.get("reason") == "Unschedulable":
                reason = scheduled.get("message", "")
                break
            assert not pod["spec"].get("nodeName"), f"untolerated pod was scheduled on {pod['spec'].get('nodeName')}"
            time.sleep(2)
        record("placement-negative", "scheduler_message", reason)
        assert "taint" in reason, reason
    finally:
        kubectl("delete", "namespace", ns, "--wait=false")


# ------------------------------------------------------------------------------------- limits (last)
@pytest.mark.req("FR-16", "NFR-06", "FT-20")
def test_resource_limits_are_enforced(pair: Pair) -> None:
    """Runs last for each runtime: the memory probe may get the target container OOM-killed."""
    pids_limit = int(env("BUGCLONE_CLUSTER_POD_PIDS_LIMIT", "0") or 0)
    threads: dict[str, Any] = {}
    host: dict[str, Any] = {}
    if pids_limit:
        threads = run_probe(pair, {"mode": "pids", "max_threads": pids_limit + 64}, command_id="pids")
        record(f"limits[{pair.runtime}]", "pids", threads)
        if pair.runtime != "runc":
            host = pod_pids_cgroup(pair.ns_a, "api")
            record(f"limits[{pair.runtime}]", "host_pids_cgroup", host)
    memory_limit_mib = pair.manifest_memory_mib // 2  # two services share the sandbox budget
    memory = run_probe(
        pair, {"mode": "memory", "memory_bytes": 2 * memory_limit_mib * 1024 * 1024}, command_id="memory"
    )
    record(f"limits[{pair.runtime}]", "memory", {**memory, "limit_mib": memory_limit_mib})
    if pair.runtime != "runc":
        node = next(
            p["spec"]["nodeName"] for p in pods(pair.ns_a) if p["metadata"].get("labels", {}).get(APP_LABEL) == "api"
        )
        record(f"limits[{pair.runtime}]", "sandbox_cgroups_after_memory_probe", gvisor_sandbox_cgroups(node))
    assert not (memory["json"] or {}).get("allocated"), memory
    if not pids_limit:
        return
    if pair.runtime == "runc":
        assert threads["json"] and threads["json"]["bounded"] is True, threads
        return
    # gVisor: guest threads are Sentry tasks, not node tasks. The kubelet's podPidsLimit bounds the
    # pod's node-side tasks (so a tenant cannot exhaust node PIDs); the guest task count is bounded
    # by the memory limit. Assert the node side, record the guest side.
    record(
        f"limits[{pair.runtime}]", "guest_threads_bounded_by_pids_limit", bool((threads["json"] or {}).get("bounded"))
    )
    assert host["cgroup"], host
    assert host["pids.max"] == str(pids_limit), host
    if host["pids.peak"] is not None:
        assert int(host["pids.peak"]) <= pids_limit, host


# ------------------------------------------------------------------------------------- §19.7 load
@pytest.mark.req("FP-26", "FT-21", "NFR-05")
def test_simultaneous_small_tasks_on_the_cluster(tmp_path: Path, h: Any, cluster_ready: None) -> None:
    """§19.7 cluster reference: N (default 20) simultaneous small accepted jobs, each provisioning its
    own sandbox, reproducing the known defect through the oracle and cleaning up."""
    count = int(env("BUGCLONE_CLUSTER_CONCURRENCY", "20"))
    runtime = env("BUGCLONE_CLUSTER_CONCURRENCY_RUNTIME", "runc")
    executor_id = f"bctest-{new_id()[-12:]}"
    runner = make_runner(tmp_path / "home", executor_id, runtime)

    async def task(index: int) -> dict[str, Any]:
        item: dict[str, Any] = {"index": index}
        t0 = time.monotonic()
        ref: RuntimeRef | None = None
        try:
            manifest = h.compile_manifest(hostile_app(h, with_db=False, memory_mib=256))
            ref = await runner.provision(h.approved(manifest), h.lease(3600))
            item["provision_s"] = round(time.monotonic() - t0, 2)
            item["status"] = ref.status.value
            t1 = time.monotonic()
            verdict, _ = await oracle_verdict(runner, ref.runtime_id, 3, f"load-{index}")
            item["verdict"] = verdict
            item["execute_s"] = round(time.monotonic() - t1, 2)
            proc = await asyncio.to_thread(kubectl, "get", "pods", "-n", ref.network_name, "-o", "json")
            item["nodes"] = (
                sorted({p["spec"].get("nodeName") for p in json.loads(proc.stdout)["items"]})
                if proc.returncode == 0
                else []
            )
        except Exception as exc:
            item["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        finally:
            if ref is not None:
                t2 = time.monotonic()
                cleaned = await runner.cleanup(ref.runtime_id, "load_test_finished")
                item["cleanup_s"] = round(time.monotonic() - t2, 2)
                item["cleaned"] = cleaned.cleaned
            item["total_s"] = round(time.monotonic() - t0, 2)
        return item

    async def all_tasks() -> list[dict[str, Any]]:
        return list(await asyncio.gather(*(task(i) for i in range(count))))

    started = time.monotonic()
    try:
        results = run(all_tasks())
    finally:
        kubectl("delete", "namespaces", "-l", f"{LABEL_EXECUTOR_ID}={executor_id}", "--wait=true", "--timeout=300s")
    wall = round(time.monotonic() - started, 2)
    leftovers = kubectl("get", "namespaces", "-l", f"{LABEL_EXECUTOR_ID}={executor_id}", "-o", "name").stdout.split()
    verdicts = [r.get("verdict") for r in results]
    totals = sorted(r["total_s"] for r in results)
    summary = {
        "tasks": count,
        "runtime": runtime,
        "wall_seconds": wall,
        "matched_failure": verdicts.count("MATCHED_FAILURE"),
        "errors": [r for r in results if "error" in r or r.get("verdict") != "MATCHED_FAILURE"],
        "cleaned": sum(1 for r in results if r.get("cleaned")),
        "leftover_namespaces": leftovers,
        "task_total_seconds": {"min": totals[0], "median": totals[len(totals) // 2], "max": totals[-1]},
        "provision_seconds_max": max((r.get("provision_s") or 0) for r in results),
        "nodes_used": sorted({n for r in results for n in r.get("nodes", [])}),
        "per_task": results,
    }
    record("concurrency", "summary", summary)
    assert summary["matched_failure"] == count, summary["errors"]
    assert summary["cleaned"] == count and leftovers == []
    selector = env("BUGCLONE_CLUSTER_NODE_SELECTOR")
    if selector:
        key, value = pair_setting(selector)
        labels = node_labels()
        assert all(labels[n].get(key) == value for n in summary["nodes_used"]), summary["nodes_used"]
