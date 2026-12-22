# SPDX-License-Identifier: Apache-2.0
"""The cluster profile as the Helm worker's sandbox backend (FP-26, stage 24).

* KubernetesRunner under a namespaced identity: every sandbox namespace first gets a RoleBinding of
  the sandbox ClusterRole to the worker's service account, so the worker needs no cluster-wide rights
  inside namespaces it does not own.
* The hardened profile maps to the gVisor RuntimeClass and never falls back to runc.
* ProfileRouter sends each sandbox to the backend of its isolation profile and keeps it there.
* kubernetes_runner_from_env reads the chart's worker environment.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from bugclone_domain.enums import RunProfile, SandboxState, SupportLevel
from bugclone_domain.errors import BackendUnavailableError, UnsupportedError
from bugclone_domain.models.app import CleanupReceipt, LaunchManifest, RuntimeRef
from bugclone_runner.kubernetes import KubernetesRunner, render_sandbox_rolebinding
from bugclone_runner.naming import namespace_name
from bugclone_runner.proc import ProcResult, minimal_env
from bugclone_runner.routing import ProfileRouter, in_cluster_kubeconfig, kubernetes_runner_from_env
from bugclone_runner.sandbox_state import list_records

SA = "bugclone:bugclone-worker"
ROLE = "bugclone-sandbox"


def _manifest(h: Any, profile: str) -> LaunchManifest:
    app = h.app_spec(
        services=[
            {
                "name": "db",
                "role": "target_database",
                "image": "postgres:16.16-alpine",
                "internal_port": 5432,
                "env_keys": ["POSTGRES_PASSWORD"],
                "healthcheck": {"kind": "pg_ready"},
            },
            {
                "name": "api",
                "role": "backend",
                "image": "bctest/demo-api:dev",
                "internal_port": 3000,
                "healthcheck": {"kind": "http_ready", "path": "/healthz"},
                "depends_on": ["db"],
            },
        ],
        runtime={"profile": profile, "ttl_seconds": 900},
    )
    manifest: LaunchManifest = h.compile_manifest(app)
    return manifest


def _ok(stdout: str = "") -> ProcResult:
    return ProcResult(argv=[], returncode=0, stdout=stdout.encode("utf-8"), stderr=b"", duration_ms=1)


class FakeKubectl:
    """Records kubectl argv and stdin; answers like a cluster that grants the worker its rights."""

    def __init__(self, *, can_i_after: int = 0) -> None:
        self.calls: list[tuple[list[str], list[dict[str, Any]]]] = []
        self.can_i_after = can_i_after
        self.can_i_asked = 0

    async def __call__(
        self, args: list[str], *, input_bytes: bytes | None = None, timeout_s: float = 60.0, max_output: int = 0
    ) -> ProcResult:
        docs = [d for d in yaml.safe_load_all(input_bytes.decode("utf-8")) if d] if input_bytes else []
        self.calls.append((list(args), docs))
        if args[:1] == ["version"]:
            return _ok(json.dumps({"serverVersion": {"gitVersion": "v1.36.4"}}))
        if args[:2] == ["auth", "can-i"]:
            if "-n" in args:
                self.can_i_asked += 1
                return _ok("yes" if self.can_i_asked > self.can_i_after else "no")
            return _ok("yes")
        return _ok("")

    def commands(self) -> list[list[str]]:
        return [args for args, _ in self.calls]


@pytest.mark.req("FP-26", "FT-20", "TH-03")
def test_sandbox_rolebinding_binds_only_the_worker_identity() -> None:
    doc = render_sandbox_rolebinding(
        namespace="bc-0123abcd", role=ROLE, service_account=SA, labels={"io.bugclone.managed": "true"}
    )
    assert doc["kind"] == "RoleBinding" and doc["metadata"]["namespace"] == "bc-0123abcd"
    assert doc["roleRef"] == {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": ROLE}
    assert doc["subjects"] == [{"kind": "ServiceAccount", "name": "bugclone-worker", "namespace": "bugclone"}]
    assert doc["metadata"]["labels"]["io.bugclone.managed"] == "true"
    for bad in ("bugclone-worker", ":x", "ns:", "a:b:c"):
        with pytest.raises(ValueError):
            render_sandbox_rolebinding(namespace="bc-0123abcd", role=ROLE, service_account=bad, labels={})


@pytest.mark.req("FP-26", "FT-20", "FR-12")
async def test_namespaced_worker_binds_the_sandbox_role_before_anything_else(tmp_path: Path, h: Any) -> None:
    runner = KubernetesRunner(
        home=tmp_path, kubectl="kubectl-test-double", sandbox_role=ROLE, service_account=SA, executor_id="bc-worker"
    )
    fake = FakeKubectl(can_i_after=2)
    runner._kubectl = fake  # type: ignore[method-assign]
    ref = await runner.provision(h.approved(_manifest(h, "cluster")), h.lease())
    ns = namespace_name(ref.runtime_id)
    commands = fake.commands()
    create = next(i for i, c in enumerate(commands) if c[:2] == ["create", "-f"])
    apply = next(i for i, c in enumerate(commands) if c[:2] == ["apply", "-f"])
    waits = [i for i, c in enumerate(commands) if c[:2] == ["auth", "can-i"] and "-n" in c]
    assert create < min(waits) and max(waits) < apply, commands
    assert len(waits) == 3  # polled until the binding was effective
    created = fake.calls[create][1]
    assert [d["kind"] for d in created] == ["Namespace", "RoleBinding"]
    assert created[0]["metadata"]["name"] == ns and created[1]["metadata"]["namespace"] == ns
    applied = fake.calls[apply][1]
    assert applied and all(d["kind"] not in ("Namespace", "RoleBinding") for d in applied)
    assert all(d["metadata"]["namespace"] == ns for d in applied)
    assert ref.status is SandboxState.READY


@pytest.mark.req("FP-26", "FR-16")
async def test_namespaced_worker_gives_up_when_the_binding_never_takes_effect(tmp_path: Path, h: Any) -> None:
    runner = KubernetesRunner(
        home=tmp_path, kubectl="kubectl-test-double", sandbox_role=ROLE, service_account=SA, rbac_wait_s=0.2
    )
    fake = FakeKubectl(can_i_after=10_000)
    runner._kubectl = fake  # type: ignore[method-assign]
    with pytest.raises(Exception, match="sandbox role"):
        await runner.provision(h.approved(_manifest(h, "cluster")), h.lease())
    commands = fake.commands()
    assert not any(c[:2] == ["apply", "-f"] for c in commands)
    assert any(c[:2] == ["delete", "namespace"] for c in commands)  # cleaned up, nothing left behind
    assert all(r.status is not SandboxState.READY for r in list_records(tmp_path))


@pytest.mark.req("FP-26", "FR-11", "TH-03")
async def test_hardened_profile_requires_the_gvisor_runtime_class(tmp_path: Path, h: Any) -> None:
    plain = KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double")
    plain._kubectl = FakeKubectl()  # type: ignore[method-assign]
    with pytest.raises(UnsupportedError, match="hardened"):
        await plain.provision(h.approved(_manifest(h, "hardened")), h.lease())
    runner = KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double", hardened_runtime_class="gvisor")
    fake = FakeKubectl()
    runner._kubectl = fake  # type: ignore[method-assign]
    await runner.provision(h.approved(_manifest(h, "hardened")), h.lease())
    applied = next(docs for args, docs in fake.calls if args[:2] == ["apply", "-f"])
    pods = [d["spec"]["template"]["spec"] for d in applied if d["kind"] == "Deployment"]
    assert pods and all(p["runtimeClassName"] == "gvisor" for p in pods)
    assert ["get", "runtimeclass", "gvisor", "-o", "name"] in fake.commands()
    # The cluster profile keeps its own (here: default runc) runtime class.
    fake2 = FakeKubectl()
    runner._kubectl = fake2  # type: ignore[method-assign]
    await runner.provision(h.approved(_manifest(h, "cluster")), h.lease())
    applied = next(docs for args, docs in fake2.calls if args[:2] == ["apply", "-f"])
    assert all("runtimeClassName" not in d["spec"]["template"]["spec"] for d in applied if d["kind"] == "Deployment")
    assert runner.runtime_class_for(RunProfile.HARDENED) == "gvisor"
    assert runner.runtime_class_for(RunProfile.CLUSTER) is None
    with pytest.raises(UnsupportedError):
        runner.runtime_class_for(RunProfile.LOCAL_TRUSTED)


@pytest.mark.req("FP-26")
async def test_preflight_reports_a_missing_hardened_runtime_class(tmp_path: Path) -> None:
    runner = KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double", hardened_runtime_class="gvisor")

    async def missing_class(args: list[str], **_: Any) -> ProcResult:
        if args[:2] == ["get", "runtimeclass"]:
            return ProcResult(argv=args, returncode=1, stdout=b"", stderr=b"NotFound", duration_ms=1)
        return await FakeKubectl()(args)

    runner._kubectl = missing_class  # type: ignore[method-assign]
    reports = {r.component: r for r in await runner.preflight()}
    hardened = reports["kubernetes-hardened-runtimeclass"]
    assert hardened.level is SupportLevel.BLOCKED and "gvisor" in hardened.detail
    assert reports["kubernetes-cluster"].level is SupportLevel.SUPPORTED


@pytest.mark.req("FP-26", "TH-03")
def test_in_cluster_kubeconfig_points_at_the_projected_token_by_path(tmp_path: Path) -> None:
    """kubectl ignores its in-cluster fallback once a flag such as --request-timeout is set, so the
    worker writes a kubeconfig that references the projected token and CA by path (never the token)."""
    sa = tmp_path / "sa"
    sa.mkdir()
    (sa / "token").write_text("synthetic-token-value", encoding="utf-8")
    (sa / "ca.crt").write_text("synthetic-ca", encoding="utf-8")
    (sa / "namespace").write_text("bugclone\n", encoding="utf-8")
    env = {"KUBERNETES_SERVICE_HOST": "10.96.0.1", "KUBERNETES_SERVICE_PORT": "443"}
    path = in_cluster_kubeconfig(tmp_path / "home", env, service_account_dir=sa)
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "synthetic-token-value" not in text
    config = yaml.safe_load(text)
    cluster = config["clusters"][0]["cluster"]
    assert cluster == {"server": "https://10.96.0.1:443", "certificate-authority": str(sa / "ca.crt")}
    assert config["users"][0]["user"] == {"tokenFile": str(sa / "token")}
    assert config["contexts"][0]["context"]["namespace"] == "bugclone"
    v6 = in_cluster_kubeconfig(
        tmp_path / "home6", {**env, "KUBERNETES_SERVICE_HOST": "fd00::1"}, service_account_dir=sa
    )
    assert v6 is not None and "https://[fd00::1]:443" in v6.read_text(encoding="utf-8")
    # Outside a pod (no service host, no token) or with an explicit KUBECONFIG: nothing is written.
    assert in_cluster_kubeconfig(tmp_path / "h2", {}, service_account_dir=sa) is None
    assert in_cluster_kubeconfig(tmp_path / "h3", {**env, "KUBECONFIG": "/x"}, service_account_dir=sa) is None
    assert in_cluster_kubeconfig(tmp_path / "h4", env, service_account_dir=tmp_path / "missing") is None
    runner = kubernetes_runner_from_env(
        home=tmp_path / "home",
        env={**env, "BUGCLONE_K8S_SANDBOX_ROLE": ROLE, "BUGCLONE_K8S_SERVICE_ACCOUNT": SA},
        service_account_dir=sa,
    )
    assert runner.kubeconfig == str(path)


@pytest.mark.req("FP-26", "FR-16")
async def test_an_unusable_cluster_names_the_blocked_checks_in_the_run_failure(tmp_path: Path, h: Any) -> None:
    """The run's failure reason says which preflight check blocked (an operator sees it in the run)."""
    runner = KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double")

    async def unreachable(args: list[str], **_: Any) -> ProcResult:
        return ProcResult(argv=args, returncode=1, stdout=b"{}", stderr=b"connection refused", duration_ms=1)

    runner._kubectl = unreachable  # type: ignore[method-assign]
    with pytest.raises(BackendUnavailableError) as caught:
        await runner.provision(h.approved(_manifest(h, "cluster")), h.lease())
    assert "kubernetes-cluster: no reachable Kubernetes cluster" in str(caught.value)
    assert caught.value.details["blocked"][0]["component"] == "kubernetes-cluster"


class FakeBackend:
    def __init__(self, backend: str, home: Path) -> None:
        self.backend = backend
        self.home = home
        self.executor_id = f"exec-{backend}"
        self.calls: list[tuple[str, Any]] = []
        self.counter = 0

    async def provision(self, manifest: Any, lease: Any, *, snapshot_dir: Path | None = None) -> RuntimeRef:
        self.counter += 1
        runtime_id = f"{self.backend}-{self.counter}"
        self.calls.append(("provision", runtime_id))
        return RuntimeRef(
            runtime_id=runtime_id,
            run_id=manifest.manifest.run_id,
            status=SandboxState.READY,
            network_name="n",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> str:
        self.calls.append(("execute_plan", runtime_id))
        return self.backend

    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt:
        self.calls.append(("cleanup", runtime_id))
        return CleanupReceipt(runtime_id=runtime_id, cleaned=True, removed=[], errors=[], duration_ms=0, reason=reason)

    async def reap_expired(self, *, now: datetime | None = None) -> list[CleanupReceipt]:
        self.calls.append(("reap", None))
        return [await self.cleanup(f"{self.backend}-old", "ttl_expired")]

    async def preflight(self) -> list[Any]:
        return [self.backend]

    async def image_digest(self, image: str) -> str:
        return "sha256:" + "0" * 64


@pytest.mark.req("FP-26", "FR-12")
async def test_router_sends_each_profile_to_its_backend_and_keeps_it_there(tmp_path: Path, h: Any) -> None:
    docker, kube = FakeBackend("docker", tmp_path), FakeBackend("kubernetes", tmp_path)
    router = ProfileRouter(docker=docker, kubernetes=kube)
    assert router.home == tmp_path
    local = await router.provision(h.approved(h.compile_manifest(h.app_spec())), h.lease())
    cluster = await router.provision(h.approved(_manifest(h, "cluster")), h.lease())
    hardened = await router.provision(h.approved(_manifest(h, "hardened")), h.lease())
    assert (local.runtime_id, cluster.runtime_id, hardened.runtime_id) == ("docker-1", "kubernetes-1", "kubernetes-2")
    assert await router.execute_plan(cluster.runtime_id, None) == "kubernetes"
    assert await router.execute_plan(local.runtime_id, None) == "docker"
    await router.cleanup(hardened.runtime_id, "done")
    assert ("cleanup", "kubernetes-2") in kube.calls and ("cleanup", "kubernetes-2") not in docker.calls
    reaped = await router.reap_expired()
    assert sorted(r.runtime_id for r in reaped) == ["docker-old", "kubernetes-old"]
    assert sorted(await router.preflight()) == ["docker", "kubernetes"]
    assert callable(getattr(router, "image_digest", None))


@pytest.mark.req("FP-26", "FR-11")
async def test_router_without_docker_refuses_local_trusted_instead_of_upgrading(tmp_path: Path, h: Any) -> None:
    kube = FakeBackend("kubernetes", tmp_path)
    router = ProfileRouter(docker=None, kubernetes=kube)
    with pytest.raises(UnsupportedError, match="local_trusted"):
        await router.provision(h.approved(h.compile_manifest(h.app_spec())), h.lease())
    assert kube.calls == []
    # Docker-only capabilities are absent, so callers see "not offered" rather than a failure later.
    assert getattr(router, "image_digest", None) is None
    assert getattr(router, "attach_fault_proxy", None) is None
    with pytest.raises(ValueError):
        ProfileRouter(docker=None, kubernetes=None)


@pytest.mark.req("FP-26", "NFR-12")
async def test_router_finds_the_backend_of_a_sandbox_after_a_restart(tmp_path: Path, h: Any) -> None:
    """A restarted worker resumes or cleans sandboxes it did not provision in this process."""
    from bugclone_runner.sandbox_state import SandboxRecord, write_record

    manifest = _manifest(h, "cluster")
    now = datetime.now(UTC)
    write_record(
        tmp_path,
        SandboxRecord(
            runtime_id="kubernetes-77",
            run_id=manifest.run_id,
            project_id=manifest.project_id,
            executor_id="exec-kubernetes",
            backend="kubernetes",
            manifest=manifest,
            created_at=now,
            expires_at=now + timedelta(hours=1),
            project_name="bc-x",
            network_name="bc-x",
        ),
    )
    docker, kube = FakeBackend("docker", tmp_path), FakeBackend("kubernetes", tmp_path)
    router = ProfileRouter(docker=docker, kubernetes=kube)
    await router.cleanup("kubernetes-77", "resume")
    assert ("cleanup", "kubernetes-77") in kube.calls and not any(c[0] == "cleanup" for c in docker.calls)


@pytest.mark.req("FP-26")
def test_kubernetes_runner_from_env_reads_the_chart_environment(tmp_path: Path) -> None:
    env = {
        "BUGCLONE_K8S_EXECUTOR_ID": "bc-release-worker",
        "BUGCLONE_K8S_RUNTIME_CLASS": "",
        "BUGCLONE_K8S_HARDENED_RUNTIME_CLASS": "gvisor",
        "BUGCLONE_K8S_NODE_SELECTOR": json.dumps({"bugclone.dev/pool": "sandbox"}),
        "BUGCLONE_K8S_TOLERATIONS": json.dumps(
            [{"key": "bugclone.dev/sandbox", "operator": "Equal", "value": "true", "effect": "NoSchedule"}]
        ),
        "BUGCLONE_K8S_SANDBOX_ROLE": ROLE,
        "BUGCLONE_K8S_SERVICE_ACCOUNT": SA,
    }
    runner = kubernetes_runner_from_env(home=tmp_path, env=env, runner_image="bugclone/runner:dev")
    assert runner.executor_id == "bc-release-worker"
    assert runner.runtime_class is None and runner.hardened_runtime_class == "gvisor"
    assert runner.node_selector == {"bugclone.dev/pool": "sandbox"}
    assert runner.tolerations[0]["key"] == "bugclone.dev/sandbox"
    assert runner.sandbox_role == ROLE and runner.service_account == SA
    assert runner.runner_image == "bugclone/runner:dev"
    for key, bad in (("BUGCLONE_K8S_NODE_SELECTOR", "[1]"), ("BUGCLONE_K8S_TOLERATIONS", "{")):
        with pytest.raises(ValueError):
            kubernetes_runner_from_env(home=tmp_path, env={**env, key: bad})
    with pytest.raises(ValueError):
        kubernetes_runner_from_env(home=tmp_path, env={**env, "BUGCLONE_K8S_SANDBOX_ROLE": ""})


@pytest.mark.req("FP-26")
def test_kubectl_inherits_the_in_cluster_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    monkeypatch.setenv("KUBECACHEDIR", "/tmp/.kube/cache")
    monkeypatch.setenv("BUGCLONE_DATABASE_URL", "postgresql://never-passed")
    env = minimal_env()
    assert env["KUBERNETES_SERVICE_HOST"] == "10.96.0.1" and env["KUBERNETES_SERVICE_PORT"] == "443"
    assert env["KUBECACHEDIR"] == "/tmp/.kube/cache"
    assert "BUGCLONE_DATABASE_URL" not in env
