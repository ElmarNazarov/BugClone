# SPDX-License-Identifier: Apache-2.0
"""Backend selection of the worker (FP-26, stage 24).

:class:`ProfileRouter` sends every sandbox to the backend of its isolation profile and keeps all later
calls for that sandbox on the same backend:

* ``cluster`` and ``hardened`` -> :class:`~bugclone_runner.kubernetes.KubernetesRunner` when the worker runs
  in Kubernetes mode (hardened = the gVisor RuntimeClass, never a runc fallback);
* ``local_trusted`` -> the Docker runner (a dedicated remote runner host in the Helm chart). Without a
  Docker runner the profile is refused; it is never upgraded or downgraded silently.

:func:`kubernetes_runner_from_env` builds the Kubernetes runner from the environment the Helm chart sets
on the worker (``BUGCLONE_K8S_*``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from bugclone_domain.enums import RunProfile
from bugclone_domain.errors import NotFoundError, UnsupportedError
from bugclone_domain.models.app import ApprovedLaunchManifest, CleanupReceipt, LeaseToken, RuntimeRef
from bugclone_runner.kubernetes import KubernetesRunner
from bugclone_runner.sandbox_state import read_record

ENV_RUNNER_MODE = "BUGCLONE_RUNNER_MODE"
MODE_KUBERNETES = "kubernetes"
#: Where Kubernetes projects the pod's service account token, CA bundle and namespace.
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")

#: Methods whose first argument is a runtime id: they always go to the backend that owns the sandbox.
RUNTIME_METHODS = frozenset(
    {
        "cleanup",
        "collect_logs",
        "composite_load",
        "composite_observe",
        "composite_reset",
        "execute",
        "execute_plan",
        "introspect_postgres",
        "issue_actor_tokens",
        "load_fixture_sql",
        "load_seed_plan",
        "renew_lease",
        "reset_database",
        "resolve_actor",
        "runtime_ref",
        "_record",
        "start_services",
        "stop_services",
        "services_running",
        "attach_fault_proxy",
        "begin_fault_attempt",
        "fault_event_logs",
    }
)
#: Capabilities only the Docker runner offers (image digests, browser engine probes, fault proxies).
DOCKER_ONLY = frozenset({"image_digest", "image_present", "browser_engines"})


class ProfileRouter:
    """One runner facade over a Docker runner and a Kubernetes runner (either may be absent)."""

    backend = "router"

    def __init__(self, *, docker: Any | None, kubernetes: Any | None) -> None:
        if docker is None and kubernetes is None:
            raise ValueError("ProfileRouter needs at least one backend")
        self.docker = docker
        self.kubernetes = kubernetes
        primary: Any = kubernetes if kubernetes is not None else docker
        self.home = Path(primary.home)
        self.executor_id = str(primary.executor_id)
        self._owner: dict[str, Any] = {}

    # ------------------------------------------------------------------ selection
    def backend_for(self, profile: RunProfile) -> Any:
        if profile in (RunProfile.CLUSTER, RunProfile.HARDENED) and self.kubernetes is not None:
            return self.kubernetes
        if profile is RunProfile.CLUSTER:
            raise UnsupportedError(
                "the cluster profile needs the Kubernetes runner",
                details={"remediation": "run the worker with worker.runner.mode=kubernetes"},
            )
        if self.docker is None:
            raise UnsupportedError(
                f"the {profile.value} profile needs a Docker runner host, which this worker does not have",
                details={
                    "profile": profile.value,
                    "remediation": "use the cluster or hardened profile, or configure worker.runner.dockerHost",
                },
            )
        return self.docker

    def _backend_of(self, runtime_id: str) -> Any:
        owner = self._owner.get(runtime_id)
        if owner is not None:
            return owner
        try:
            backend = read_record(self.home, runtime_id).backend
        except (NotFoundError, OSError, ValueError):
            backend = ""
        for candidate in (self.kubernetes, self.docker):
            if candidate is not None and getattr(candidate, "backend", None) == backend:
                return candidate
        return self.docker if self.docker is not None else self.kubernetes

    # ------------------------------------------------------------------ lifecycle
    async def provision(
        self, manifest: ApprovedLaunchManifest, lease: LeaseToken, *, snapshot_dir: Path | None = None
    ) -> RuntimeRef:
        backend = self.backend_for(manifest.manifest.runtime.profile)
        ref: RuntimeRef = await backend.provision(manifest, lease, snapshot_dir=snapshot_dir)
        self._owner[ref.runtime_id] = backend
        return ref

    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt:
        receipt: CleanupReceipt = await self._backend_of(runtime_id).cleanup(runtime_id, reason)
        self._owner.pop(runtime_id, None)
        return receipt

    async def reap_expired(self, *, now: datetime | None = None) -> list[CleanupReceipt]:
        out: list[CleanupReceipt] = []
        for backend in (self.docker, self.kubernetes):
            if backend is not None:
                out.extend(await backend.reap_expired(now=now))
        return out

    async def preflight(self) -> list[Any]:
        out: list[Any] = []
        for backend in (self.docker, self.kubernetes):
            if backend is not None:
                out.extend(await backend.preflight())
        return out

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if name in RUNTIME_METHODS:
            if self.docker is None and not hasattr(self.kubernetes, name):
                raise AttributeError(name)

            def routed(runtime_id: str, *args: Any, **kwargs: Any) -> Any:
                backend = self._backend_of(runtime_id)
                method = getattr(backend, name, None)
                if method is None:
                    raise UnsupportedError(
                        f"{name} is not available for sandboxes of the {getattr(backend, 'backend', '?')} backend"
                    )
                return method(runtime_id, *args, **kwargs)

            return routed
        if name in DOCKER_ONLY and self.docker is not None:
            return getattr(self.docker, name)
        raise AttributeError(name)


def _json_env(env: Mapping[str, str], key: str, kind: type) -> Any:
    raw = (env.get(key) or "").strip()
    if not raw:
        return kind()
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"{key} is not valid JSON") from exc
    if not isinstance(value, kind):
        raise ValueError(f"{key} must be a JSON {kind.__name__}")
    return value


def in_cluster_kubeconfig(
    home: Path, env: Mapping[str, str] | None = None, *, service_account_dir: Path = SERVICE_ACCOUNT_DIR
) -> Path | None:
    """Write a kubeconfig for the pod's own service account and return its path (None outside a pod).

    kubectl falls back to its in-cluster configuration only when no flag changes the client defaults;
    the runner always passes ``--request-timeout``, which makes kubectl try ``localhost:8080`` instead.
    The file references the projected token and CA bundle **by path** (``tokenFile`` is re-read, so token
    rotation keeps working); it never contains the token. An explicit ``KUBECONFIG`` wins.
    """
    source = os.environ if env is None else env
    host = (source.get("KUBERNETES_SERVICE_HOST") or "").strip()
    port = (source.get("KUBERNETES_SERVICE_PORT") or "").strip()
    token, ca = service_account_dir / "token", service_account_dir / "ca.crt"
    if source.get("KUBECONFIG") or not host or not port.isdigit() or not token.is_file() or not ca.is_file():
        return None
    server = f"https://[{host}]:{port}" if ":" in host else f"https://{host}:{port}"
    namespace_file = service_account_dir / "namespace"
    namespace = namespace_file.read_text(encoding="utf-8").strip() if namespace_file.is_file() else "default"
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": "in-cluster", "cluster": {"server": server, "certificate-authority": str(ca)}}],
        "users": [{"name": "service-account", "user": {"tokenFile": str(token)}}],
        "contexts": [
            {
                "name": "in-cluster",
                "context": {"cluster": "in-cluster", "user": "service-account", "namespace": namespace},
            }
        ],
        "current-context": "in-cluster",
    }
    home.mkdir(parents=True, exist_ok=True)
    path = home / "kubeconfig-in-cluster.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    return path


def kubernetes_runner_from_env(
    *,
    home: Path,
    env: Mapping[str, str] | None = None,
    runner_image: str | None = None,
    browser_image: str | None = None,
    service_account_dir: Path = SERVICE_ACCOUNT_DIR,
) -> KubernetesRunner:
    """The worker's Kubernetes runner from ``BUGCLONE_K8S_*`` (set by the Helm chart):

    * ``BUGCLONE_K8S_EXECUTOR_ID`` - stable owner label of the sandbox namespaces (survives pod restarts
      so a new worker pod reaps what an old one left behind)
    * ``BUGCLONE_K8S_RUNTIME_CLASS`` / ``BUGCLONE_K8S_HARDENED_RUNTIME_CLASS`` - cluster / hardened profile
    * ``BUGCLONE_K8S_NODE_SELECTOR`` (JSON object), ``BUGCLONE_K8S_TOLERATIONS`` (JSON list) - sandbox pool
    * ``BUGCLONE_K8S_SANDBOX_ROLE``, ``BUGCLONE_K8S_SERVICE_ACCOUNT`` (``namespace:name``) - per-namespace binding
    """
    source = os.environ if env is None else env
    role = (source.get("BUGCLONE_K8S_SANDBOX_ROLE") or "").strip()
    account = (source.get("BUGCLONE_K8S_SERVICE_ACCOUNT") or "").strip()
    if not role or not account:
        raise ValueError("BUGCLONE_K8S_SANDBOX_ROLE and BUGCLONE_K8S_SERVICE_ACCOUNT are required in Kubernetes mode")
    kubeconfig = in_cluster_kubeconfig(home, source, service_account_dir=service_account_dir)
    return KubernetesRunner(
        home=home,
        kubeconfig=str(kubeconfig) if kubeconfig else None,
        executor_id=(source.get("BUGCLONE_K8S_EXECUTOR_ID") or "").strip() or "kubernetes",
        runner_image=runner_image,
        browser_image=browser_image,
        runtime_class=(source.get("BUGCLONE_K8S_RUNTIME_CLASS") or "").strip() or None,
        hardened_runtime_class=(source.get("BUGCLONE_K8S_HARDENED_RUNTIME_CLASS") or "").strip() or None,
        node_selector=_json_env(source, "BUGCLONE_K8S_NODE_SELECTOR", dict),
        tolerations=_json_env(source, "BUGCLONE_K8S_TOLERATIONS", list),
        sandbox_role=role,
        service_account=account,
    )


def kubernetes_mode(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return (source.get(ENV_RUNNER_MODE) or "").strip() == MODE_KUBERNETES
