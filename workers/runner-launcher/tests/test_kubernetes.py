# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import shutil
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import BackendUnavailableError, UnsupportedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import LaunchManifest
from bugclone_domain.protocols import ExecutionLimits
from bugclone_runner.constants import LABEL_EXECUTOR_ID, LABEL_RUNTIME_ID, RECEIPT_STDOUT_BEGIN, RECEIPT_STDOUT_END
from bugclone_runner.envs import SyntheticEnv
from bugclone_runner.kubernetes import (
    KubernetesRunner,
    label_value,
    parse_stdout_receipt,
    render_executor_job,
    render_kubernetes_manifests,
    to_yaml_stream,
)
from bugclone_runner.naming import namespace_name
from bugclone_runner.sandbox_state import list_records

EXPIRES = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"


def _cluster_manifest(h: Any) -> LaunchManifest:
    app = h.app_spec(
        services=[
            {
                "name": "db",
                "role": "target_database",
                "image": "postgres:16.16-alpine",
                "internal_port": 5432,
                "env_keys": ["POSTGRES_PASSWORD"],
                "healthcheck": {"kind": "pg_ready"},
                "volumes": [{"name": "pgdata", "mount_path": "/var/lib/postgresql/data"}],
            },
            {
                "name": "api",
                "role": "backend",
                "image": "ghcr.io/acme/api@sha256:" + "a" * 64,
                "internal_port": 8080,
                "env": {"LOG_LEVEL": "debug"},
                "env_keys": ["DATABASE_URL"],
                "healthcheck": {"kind": "http_ready", "path": "healthz"},
                "volumes": [{"name": "scratch", "mount_path": "/scratch", "kind": "tmpfs"}],
            },
        ],
        runtime={"profile": "cluster", "cpu_cores": 2, "memory_mib": 2048, "disk_mib": 4096, "ttl_seconds": 900},
    )
    return h.compile_manifest(app)


def _render(h: Any, **kwargs: Any) -> tuple[LaunchManifest, list[dict[str, Any]], SyntheticEnv]:
    manifest = _cluster_manifest(h)
    env = SyntheticEnv(b"k" * 32)
    docs = render_kubernetes_manifests(
        manifest, runtime_id=RUNTIME_ID, executor_id="kube-test", expires_at=EXPIRES, env=env, **kwargs
    )
    return manifest, docs, env


def _by_kind(docs: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [d for d in docs if d["kind"] == kind]


@pytest.mark.req("FR-12", "NFR-23", "T-06")
def test_namespace_and_default_deny_network_policies(h: Any) -> None:
    _, docs, _ = _render(h)
    assert docs[0]["kind"] == "Namespace"
    ns = namespace_name(RUNTIME_ID)
    assert docs[0]["metadata"]["name"] == ns
    labels = docs[0]["metadata"]["labels"]
    assert labels[LABEL_RUNTIME_ID] == RUNTIME_ID and labels[LABEL_EXECUTOR_ID] == "kube-test"
    assert labels["pod-security.kubernetes.io/enforce"] == "baseline"
    assert docs[0]["metadata"]["annotations"]["org.bugclone.expires_at-full"] == str(int(EXPIRES.timestamp()))
    policies = {p["metadata"]["name"]: p["spec"] for p in _by_kind(docs, "NetworkPolicy")}
    assert policies["default-deny-all"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
    assert policies["allow-intra-namespace"]["egress"] == [{"to": [{"podSelector": {}}]}]
    dns = policies["allow-cluster-dns"]["egress"][0]
    assert {p["port"] for p in dns["ports"]} == {53}
    assert dns["to"][0]["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "kube-system"}
    for doc in docs[1:]:
        assert doc["metadata"]["namespace"] == ns


@pytest.mark.req("FR-16", "NFR-06")
def test_quota_and_limit_range(h: Any) -> None:
    _, docs, _ = _render(h)
    quota = _by_kind(docs, "ResourceQuota")[0]["spec"]["hard"]
    assert quota["services.nodeports"] == "0" and quota["services.loadbalancers"] == "0"
    assert quota["persistentvolumeclaims"] == "0"
    assert quota["limits.ephemeral-storage"] == f"{4096 + 1024}Mi"
    assert _by_kind(docs, "LimitRange")[0]["spec"]["limits"][0]["type"] == "Container"


@pytest.mark.req("FR-11", "TH-03", "TH-13")
def test_deployments_are_locked_down_and_secrets_not_inline(h: Any) -> None:
    manifest, docs, env = _render(h, runtime_class="gvisor")
    deployments = {d["metadata"]["name"]: d for d in _by_kind(docs, "Deployment")}
    assert set(deployments) == {"db", "api"}
    for dep in deployments.values():
        pod = dep["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert pod["hostNetwork"] is False and pod["hostPID"] is False and pod["hostIPC"] is False
        assert pod["runtimeClassName"] == "gvisor"
        container = pod["containers"][0]
        sc = container["securityContext"]
        assert sc["allowPrivilegeEscalation"] is False and sc["privileged"] is False
        assert sc["seccompProfile"] == {"type": "RuntimeDefault"}
        assert "limits" in container["resources"]
        assert all("hostPath" not in v for v in pod.get("volumes", []))
    api = deployments["api"]["spec"]["template"]["spec"]["containers"][0]
    assert {"name": "LOG_LEVEL", "value": "debug"} in api["env"]
    db_url = next(e for e in api["env"] if e["name"] == "DATABASE_URL")
    assert db_url["valueFrom"]["secretKeyRef"] == {"name": "bc-env", "key": "api.DATABASE_URL"}
    assert api["readinessProbe"]["httpGet"] == {"path": "/healthz", "port": 8080}
    db = deployments["db"]["spec"]["template"]["spec"]
    assert db["containers"][0]["readinessProbe"]["exec"]["command"][0] == "pg_isready"
    assert {"name": "pgdata", "emptyDir": {}} in db["volumes"]
    api_volumes = deployments["api"]["spec"]["template"]["spec"]["volumes"]
    assert {"name": "scratch", "emptyDir": {"medium": "Memory"}} in api_volumes
    secret = _by_kind(docs, "Secret")[0]
    expected_db_url = env.service_value(RUNTIME_ID, manifest, manifest.services[1], "DATABASE_URL")
    assert secret["stringData"]["api.DATABASE_URL"] == expected_db_url
    assert expected_db_url.startswith("postgresql://")
    services = {s["metadata"]["name"]: s["spec"] for s in _by_kind(docs, "Service")}
    assert services["api"]["type"] == "ClusterIP" and services["api"]["ports"][0]["port"] == 8080
    assert yaml.safe_load_all(to_yaml_stream(docs))


@pytest.mark.req("FR-24", "FR-16")
def test_executor_job_is_restricted() -> None:
    job = render_executor_job(
        namespace="bc-ns", name="bc-exec-1", image="bugclone/runner:dev", labels={"org.bugclone.runtime_id": "r"},
        secret_name="bc-exec-1", deadline_s=30,
    )[0]  # fmt: skip
    assert job["spec"]["backoffLimit"] == 0 and job["spec"]["activeDeadlineSeconds"] == 30
    pod = job["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["securityContext"]["runAsNonRoot"] is True and pod["securityContext"]["runAsUser"] == 10001
    container = pod["containers"][0]
    assert container["args"][-2:] == ["--out", "-"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["in"]["secret"]["secretName"] == "bc-exec-1"
    assert job["metadata"]["labels"]["org.bugclone.role"] == "executor"


SANDBOX_POOL = {"bugclone.dev/pool": "sandbox"}
SANDBOX_TOLERATIONS = [{"key": "bugclone.dev/sandbox", "operator": "Equal", "value": "true", "effect": "NoSchedule"}]


@pytest.mark.req("FP-26", "FT-20")
def test_sandbox_pods_carry_dedicated_node_placement(h: Any) -> None:
    """Stage 24: sandboxes go to dedicated runner nodes, never next to the control plane."""
    _, docs, _ = _render(h, node_selector=SANDBOX_POOL, tolerations=SANDBOX_TOLERATIONS)
    deployments = _by_kind(docs, "Deployment")
    assert deployments
    for doc in deployments:
        pod = doc["spec"]["template"]["spec"]
        assert pod["nodeSelector"] == SANDBOX_POOL
        assert pod["tolerations"] == SANDBOX_TOLERATIONS
    job = render_executor_job(
        namespace="bc-ns", name="bc-exec-1", image="bugclone/runner:dev", labels={}, secret_name="bc-exec-1",
        deadline_s=30, node_selector=SANDBOX_POOL, tolerations=SANDBOX_TOLERATIONS,
    )[0]  # fmt: skip
    pod = job["spec"]["template"]["spec"]
    assert pod["nodeSelector"] == SANDBOX_POOL and pod["tolerations"] == SANDBOX_TOLERATIONS
    # The caller's objects are copied, not shared between documents.
    pod["nodeSelector"]["x"] = "y"
    assert SANDBOX_POOL == {"bugclone.dev/pool": "sandbox"}
    # Without placement the scheduler decides (no empty selector or toleration keys are emitted).
    _, plain, _ = _render(h)
    for doc in _by_kind(plain, "Deployment"):
        assert "nodeSelector" not in doc["spec"]["template"]["spec"]
        assert "tolerations" not in doc["spec"]["template"]["spec"]


@pytest.mark.req("FP-26")
def test_runner_rejects_invalid_node_placement(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double", node_selector={"": "sandbox"})
    with pytest.raises(ValueError):
        KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double", tolerations=[{"effect": "Evict"}])
    runner = KubernetesRunner(
        home=tmp_path, kubectl="kubectl-test-double", node_selector=SANDBOX_POOL, tolerations=SANDBOX_TOLERATIONS
    )
    assert runner.node_selector == SANDBOX_POOL and runner.tolerations == SANDBOX_TOLERATIONS


@pytest.mark.req("FR-24")
def test_stdout_receipt_parsing_and_labels() -> None:
    text = f'noise\n{RECEIPT_STDOUT_BEGIN}\n{{"a": 1}}\n{RECEIPT_STDOUT_END}\n'
    assert json.loads(parse_stdout_receipt(text) or "") == {"a": 1}
    assert parse_stdout_receipt("nothing") is None
    assert label_value("a/b:c") == "a-b-c"
    assert len(label_value("x" * 100)) == 63
    assert label_value("---") == "x"


def _unreachable_kubeconfig(tmp_path: Path) -> Path:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": "none", "cluster": {"server": f"https://127.0.0.1:{port}"}}],
        "users": [{"name": "none", "user": {}}],
        "contexts": [{"name": "none", "context": {"cluster": "none", "user": "none"}}],
        "current-context": "none",
    }
    path = tmp_path / "kubeconfig"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


@pytest.mark.req("FR-16", "T-30")
async def test_preflight_blocked_without_cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, h: Any) -> None:
    missing = KubernetesRunner(home=tmp_path, kubectl=str(tmp_path / "no-kubectl-here"))
    reports = await missing.preflight()
    assert [(r.component, r.level) for r in reports] == [("kubectl", SupportLevel.BLOCKED)]
    assert reports[0].remediation
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not installed; unreachable-cluster path not testable")
    monkeypatch.setenv("KUBECONFIG", str(_unreachable_kubeconfig(tmp_path)))
    runner = KubernetesRunner(home=tmp_path, request_timeout_s=3)
    reports = await runner.preflight()
    assert [(r.component, r.level) for r in reports] == [("kubernetes-cluster", SupportLevel.BLOCKED)]
    with pytest.raises(BackendUnavailableError):
        await runner.provision(h.approved(_cluster_manifest(h)), h.lease())
    assert list_records(tmp_path) == []


@pytest.mark.req("FR-11")
async def test_kubernetes_runner_rejects_non_cluster_profiles(tmp_path: Path, h: Any) -> None:
    runner = KubernetesRunner(home=tmp_path, kubectl=str(tmp_path / "no-kubectl-here"))
    with pytest.raises(UnsupportedError):
        await runner.provision(h.approved(h.compile_manifest(h.app_spec())), h.lease())


@pytest.mark.req("FR-12", "FR-16", "T-06")
@pytest.mark.integration
async def test_live_cluster_round_trip(tmp_path: Path, h: Any) -> None:
    """Runs only against a reachable cluster (KUBECONFIG); skipped otherwise."""
    runner = KubernetesRunner(home=tmp_path, executor_id=f"bctest-{new_id()[-12:]}")
    reports = await runner.preflight()
    if any(r.level is SupportLevel.BLOCKED for r in reports):
        pytest.skip("no reachable Kubernetes cluster with namespace permissions")
    app = h.app_spec(
        services=[
            {
                "name": "db",
                "role": "target_database",
                "image": "postgres:16.16-alpine",
                "internal_port": 5432,
                "env_keys": ["POSTGRES_PASSWORD"],
                "healthcheck": {"kind": "pg_ready"},
            }
        ],
        api_service=None,
        runtime={"profile": "cluster", "ttl_seconds": 900},
    )
    ref = await runner.provision(h.approved(h.compile_manifest(app)), h.lease())
    try:
        await runner.reset_database(ref.runtime_id, schema_sql="CREATE TABLE t (id int PRIMARY KEY);")
        loaded = await runner.load_fixture_sql(ref.runtime_id, "INSERT INTO t VALUES (1);")
        assert loaded["loaded"] and loaded["row_counts"] == {"public.t": 1}
        reaped = await runner.reap_expired(now=ref.expires_at + timedelta(seconds=1))
        assert [r.runtime_id for r in reaped] == [ref.runtime_id]
    finally:
        await runner.cleanup(ref.runtime_id, "test_finished")
    assert ExecutionLimits().timeout_ms > 0
