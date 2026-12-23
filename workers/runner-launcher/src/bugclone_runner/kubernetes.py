# SPDX-License-Identifier: Apache-2.0
"""Cluster execution profile (§19.2 Runtime, stage 24): one namespace per sandbox.

Rendering (pure, unit-tested): Namespace with ownership labels and Pod Security labels, a
default-deny NetworkPolicy plus intra-namespace and DNS allowances (no egress outside the
namespace), ResourceQuota/LimitRange from the manifest limits, a Deployment + ClusterIP Service per
app service (no service-account token, no privilege escalation, readiness probes from the
HealthSpec), and Jobs for executors (runner image, restricted security context, plan/context from
a Secret, receipt on stdout). Kubernetes alone is not an isolation boundary: the NetworkPolicy is
only enforced when the cluster CNI supports it, which ``preflight`` reports.

:class:`KubernetesRunner` applies these documents with ``kubectl``; ``preflight`` returns BLOCKED
when no cluster is reachable.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import secrets
import shutil
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import RunProfile, SandboxState, SupportLevel
from bugclone_domain.errors import BackendUnavailableError, ConflictError, PolicyDeniedError, UnsupportedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import (
    ApprovedLaunchManifest,
    CleanupReceipt,
    HealthcheckKind,
    HealthSpec,
    LaunchManifest,
    LeaseToken,
    RuntimeRef,
    ServiceSpec,
)
from bugclone_domain.models.oracle import ExecutionReceipt
from bugclone_domain.models.platform import CapabilityReport
from bugclone_domain.protocols import ExecutionLimits
from bugclone_runner.compose_render import TARGET_CAP_DROP, per_service_limits, runtime_labels
from bugclone_runner.constants import (
    CONTAINER_TMP,
    CONTEXT_PATH,
    EXECUTOR_UID,
    IN_DIR,
    LABEL_EXECUTOR_ID,
    LABEL_EXPIRES_AT,
    LABEL_ROLE,
    LABEL_RUNTIME_ID,
    LABEL_SERVICE,
    OUT_DIR,
    PLAN_PATH,
    RECEIPT_STDOUT_BEGIN,
    RECEIPT_STDOUT_END,
    ROLE_EXECUTOR,
    ROLE_TARGET,
)
from bugclone_runner.context import SandboxContext
from bugclone_runner.envs import ActorCredentialSource, EnvValueSource, SyntheticEnv, is_postgres
from bugclone_runner.naming import epoch_seconds, from_epoch_seconds, namespace_name, project_name
from bugclone_runner.policy import validate_launch_manifest
from bugclone_runner.proc import ProcResult, minimal_env, run_process
from bugclone_runner.receipts import infra_error_receipt, tail_excerpt, utcnow
from bugclone_runner.runner_base import SandboxRunnerBase
from bugclone_runner.sandbox_state import SandboxRecord, list_records, sandbox_dir, write_record, write_tombstone
from bugclone_runner.segments import Segment
from bugclone_runner.settings import default_browser_image, default_runner_image

ENV_SECRET = "bc-env"
_LABEL_VALUE = re.compile(r"[^A-Za-z0-9_.-]")
APP_LABEL = "app.kubernetes.io/name"
EXECUTOR_CPU = "1"
EXECUTOR_MEMORY_MIB = 512
SANDBOX_ROLEBINDING = "bugclone-sandbox-worker"
_DNS_LABEL = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")


def label_value(value: str) -> str:
    """Kubernetes-valid label value (<=63 chars, alphanumeric at both ends)."""
    cleaned = _LABEL_VALUE.sub("-", value)[:63].strip("-_.")
    return cleaned or "x"


def _labels(base: Mapping[str, str], **extra: str) -> dict[str, str]:
    return {k: label_value(v) for k, v in {**base, **extra}.items()}


_TOLERATION_EFFECTS = frozenset({"NoSchedule", "PreferNoSchedule", "NoExecute"})
_TOLERATION_OPERATORS = frozenset({"Equal", "Exists"})


def validate_placement(
    node_selector: Mapping[str, str] | None, tolerations: Sequence[Mapping[str, Any]] | None
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Checked copies of the dedicated-node placement (stage 24: sandboxes never share the control
    plane's nodes). Raises ``ValueError`` for an empty selector key or value, or a malformed toleration."""
    selector: dict[str, str] = {}
    for key, value in (node_selector or {}).items():
        if not isinstance(key, str) or not key or not isinstance(value, str) or not value:
            raise ValueError("node selector keys and values must be non-empty strings")
        selector[key] = value
    checked: list[dict[str, Any]] = []
    for toleration in tolerations or ():
        item = dict(toleration)
        unknown = set(item) - {"key", "operator", "value", "effect", "tolerationSeconds"}
        if unknown:
            raise ValueError(f"unknown toleration fields: {sorted(unknown)}")
        if item.get("operator", "Equal") not in _TOLERATION_OPERATORS:
            raise ValueError("toleration operator must be Equal or Exists")
        if "effect" in item and item["effect"] not in _TOLERATION_EFFECTS:
            raise ValueError("toleration effect must be NoSchedule, PreferNoSchedule or NoExecute")
        if item.get("operator", "Equal") == "Equal" and not item.get("key"):
            raise ValueError("an Equal toleration needs a key")
        checked.append(item)
    return selector, checked


def _apply_placement(
    pod_spec: dict[str, Any],
    node_selector: Mapping[str, str] | None,
    tolerations: Sequence[Mapping[str, Any]] | None,
) -> None:
    if node_selector:
        pod_spec["nodeSelector"] = dict(node_selector)
    if tolerations:
        pod_spec["tolerations"] = [copy.deepcopy(dict(t)) for t in tolerations]


def _cpu(cores: float) -> str:
    return f"{max(1, round(cores * 1000))}m"


def _readiness_probe(svc: ServiceSpec, user: str) -> dict[str, Any] | None:
    hc: HealthSpec = svc.healthcheck
    port = hc.port or svc.internal_port
    timing = {
        "periodSeconds": max(1, round(hc.interval_s)),
        "timeoutSeconds": max(1, min(30, round(hc.interval_s * 2))),
        "failureThreshold": hc.retries,
    }
    if hc.kind is HealthcheckKind.HTTP_READY and port:
        return {"httpGet": {"path": hc.path if hc.path.startswith("/") else "/" + hc.path, "port": port}, **timing}
    if hc.kind is HealthcheckKind.TCP_READY and port:
        return {"tcpSocket": {"port": port}, **timing}
    command: list[str] | None = None
    if hc.kind is HealthcheckKind.PG_READY:
        command = ["pg_isready", "-q", "-h", "127.0.0.1", "-p", str(port or 5432), "-U", user]
    elif hc.kind is HealthcheckKind.MYSQL_READY:
        command = ["mysqladmin", "ping", "-h", "127.0.0.1", "--silent"]
    elif hc.kind is HealthcheckKind.REDIS_READY:
        command = ["redis-cli", "ping"]
    elif hc.kind is HealthcheckKind.MONGO_READY:
        command = ["mongosh", "--quiet", "--eval", "db.adminCommand('ping').ok"]
    elif hc.kind is HealthcheckKind.COMMAND and hc.argv:
        command = list(hc.argv)
    return {"exec": {"command": command}, **timing} if command else None


def render_kubernetes_manifests(
    manifest: LaunchManifest,
    *,
    runtime_id: str,
    executor_id: str,
    expires_at: datetime,
    env: SyntheticEnv,
    lease_id: str | None = None,
    runtime_class: str | None = None,
    node_selector: Mapping[str, str] | None = None,
    tolerations: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """All documents of one cluster sandbox (Namespace first). Injected env values are carried in a
    Secret that is applied over stdin and never written to disk. ``node_selector``/``tolerations``
    pin every sandbox pod to the dedicated runner nodes."""
    ns = namespace_name(runtime_id)
    base = runtime_labels(
        manifest, runtime_id=runtime_id, executor_id=executor_id, expires_at=expires_at, lease_id=lease_id
    )
    labels = _labels(base)
    rt = manifest.runtime
    n = max(1, len(manifest.services))
    limits = per_service_limits(manifest)
    disk_per_service = max(256, rt.disk_mib // n)
    docs: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": ns,
                "labels": {
                    **labels,
                    "pod-security.kubernetes.io/enforce": "baseline",
                    "pod-security.kubernetes.io/warn": "restricted",
                },
                "annotations": {f"{k}-full": v for k, v in base.items()},
            },
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "default-deny-all", "namespace": ns, "labels": labels},
            "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "allow-intra-namespace", "namespace": ns, "labels": labels},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [{"from": [{"podSelector": {}}]}],
                "egress": [{"to": [{"podSelector": {}}]}],
            },
        },
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "allow-cluster-dns", "namespace": ns, "labels": labels},
            "spec": {
                "podSelector": {},
                "policyTypes": ["Egress"],
                "egress": [
                    {
                        "to": [
                            {
                                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                            }
                        ],
                        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
                    }
                ],
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ResourceQuota",
            "metadata": {"name": "sandbox-quota", "namespace": ns, "labels": labels},
            "spec": {
                "hard": {
                    "limits.cpu": _cpu(rt.cpu_cores + 2),
                    "limits.memory": f"{rt.memory_mib + 2 * EXECUTOR_MEMORY_MIB}Mi",
                    "limits.ephemeral-storage": f"{rt.disk_mib + 1024}Mi",
                    "pods": str(len(manifest.services) + 4),
                    "services.loadbalancers": "0",
                    "services.nodeports": "0",
                    "persistentvolumeclaims": "0",
                }
            },
        },
        {
            "apiVersion": "v1",
            "kind": "LimitRange",
            "metadata": {"name": "sandbox-defaults", "namespace": ns, "labels": labels},
            "spec": {
                "limits": [
                    {
                        "type": "Container",
                        "default": {
                            "cpu": EXECUTOR_CPU,
                            "memory": f"{EXECUTOR_MEMORY_MIB}Mi",
                            "ephemeral-storage": "256Mi",
                        },
                        "defaultRequest": {"cpu": "50m", "memory": "64Mi", "ephemeral-storage": "64Mi"},
                    }
                ]
            },
        },
    ]
    secret_data: dict[str, str] = {}
    for svc in manifest.services:
        for key, value in env.injected_env(runtime_id, manifest, svc).items():
            secret_data[f"{svc.name}.{key}"] = value
    if secret_data:
        docs.append(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": ENV_SECRET, "namespace": ns, "labels": labels},
                "type": "Opaque",
                "stringData": secret_data,
            }
        )
    for svc in manifest.services:
        svc_labels = _labels(base, **{LABEL_SERVICE: svc.name, LABEL_ROLE: ROLE_TARGET, APP_LABEL: svc.name})
        selector = {APP_LABEL: svc.name, LABEL_RUNTIME_ID: label_value(runtime_id)}
        env_list: list[dict[str, Any]] = [{"name": k, "value": v} for k, v in svc.env.items()]
        env_list += [
            {"name": key, "valueFrom": {"secretKeyRef": {"name": ENV_SECRET, "key": f"{svc.name}.{key}"}}}
            for key in svc.env_keys
        ]
        mounts = [{"name": vol.name, "mountPath": vol.mount_path} for vol in svc.volumes]
        volumes = [
            {"name": vol.name, "emptyDir": {"medium": "Memory"} if vol.kind == "tmpfs" else {}} for vol in svc.volumes
        ]
        container: dict[str, Any] = {
            "name": svc.name,
            "image": svc.image,
            "imagePullPolicy": "IfNotPresent",
            "env": env_list,
            "resources": {
                "limits": {
                    "cpu": _cpu(limits["cpus"]),
                    "memory": f"{limits['memory_mib']}Mi",
                    "ephemeral-storage": f"{disk_per_service}Mi",
                },
                "requests": {"cpu": "50m", "memory": "64Mi", "ephemeral-storage": "64Mi"},
            },
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "privileged": False,
                "capabilities": {"drop": list(TARGET_CAP_DROP)},
                "seccompProfile": {"type": "RuntimeDefault"},
            },
        }
        if svc.command:
            container["args"] = list(svc.command)
        if svc.internal_port:
            container["ports"] = [{"containerPort": svc.internal_port, "name": "svc"}]
        if mounts:
            container["volumeMounts"] = mounts
        user = env.database_endpoint(runtime_id, manifest, svc).user if is_postgres(svc) else "postgres"
        probe = _readiness_probe(svc, user)
        if probe:
            container["readinessProbe"] = probe
        pod_spec: dict[str, Any] = {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "hostNetwork": False,
            "hostPID": False,
            "hostIPC": False,
            "containers": [container],
            "terminationGracePeriodSeconds": 5,
        }
        if volumes:
            pod_spec["volumes"] = volumes
        if runtime_class:
            pod_spec["runtimeClassName"] = runtime_class
        _apply_placement(pod_spec, node_selector, tolerations)
        docs.append(
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": svc.name, "namespace": ns, "labels": svc_labels},
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": selector},
                    "strategy": {"type": "Recreate"},
                    "template": {"metadata": {"labels": svc_labels}, "spec": pod_spec},
                },
            }
        )
        if svc.internal_port:
            docs.append(
                {
                    "apiVersion": "v1",
                    "kind": "Service",
                    "metadata": {"name": svc.name, "namespace": ns, "labels": svc_labels},
                    "spec": {
                        "type": "ClusterIP",
                        "selector": selector,
                        "ports": [{"name": "svc", "port": svc.internal_port, "targetPort": svc.internal_port}],
                    },
                }
            )
    return docs


def render_executor_job(
    *,
    namespace: str,
    name: str,
    image: str,
    labels: Mapping[str, str],
    secret_name: str,
    deadline_s: int,
    runtime_class: str | None = None,
    node_selector: Mapping[str, str] | None = None,
    tolerations: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Secret-backed runner Job: restricted pod security, read-only root FS, receipt on stdout."""
    job_labels = _labels(labels, **{LABEL_ROLE: ROLE_EXECUTOR})
    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": EXECUTOR_UID,
            "runAsGroup": EXECUTOR_UID,
            "fsGroup": EXECUTOR_UID,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [
            {
                "name": "executor",
                "image": image,
                "imagePullPolicy": "IfNotPresent",
                "args": ["--plan", PLAN_PATH, "--context", CONTEXT_PATH, "--out", "-"],
                "resources": {
                    "limits": {"cpu": EXECUTOR_CPU, "memory": f"{EXECUTOR_MEMORY_MIB}Mi", "ephemeral-storage": "256Mi"},
                    "requests": {"cpu": "100m", "memory": "128Mi", "ephemeral-storage": "64Mi"},
                },
                "securityContext": {
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
                "volumeMounts": [
                    {"name": "in", "mountPath": IN_DIR, "readOnly": True},
                    {"name": "out", "mountPath": OUT_DIR},
                    {"name": "tmp", "mountPath": CONTAINER_TMP},
                ],
            }
        ],
        "volumes": [
            {"name": "in", "secret": {"secretName": secret_name, "defaultMode": 0o440}},
            {"name": "out", "emptyDir": {"sizeLimit": "64Mi"}},
            {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}},
        ],
    }
    if runtime_class:
        pod_spec["runtimeClassName"] = runtime_class
    _apply_placement(pod_spec, node_selector, tolerations)
    return [
        {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": namespace, "labels": job_labels},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": max(10, deadline_s),
                "ttlSecondsAfterFinished": 300,
                "template": {"metadata": {"labels": job_labels}, "spec": pod_spec},
            },
        }
    ]


def parse_service_account(value: str) -> tuple[str, str]:
    """``namespace:name`` of a Kubernetes service account; raises ``ValueError`` otherwise."""
    parts = value.split(":")
    if len(parts) != 2 or not all(_DNS_LABEL.fullmatch(p) for p in parts):
        raise ValueError("service account must be given as <namespace>:<name>")
    return parts[0], parts[1]


def render_sandbox_rolebinding(
    *, namespace: str, role: str, service_account: str, labels: Mapping[str, str]
) -> dict[str, Any]:
    """RoleBinding of the sandbox ClusterRole to the worker's service account inside one sandbox
    namespace. The worker holds no rights inside namespaces it has not bound this way."""
    sa_namespace, sa_name = parse_service_account(service_account)
    if not _DNS_LABEL.fullmatch(role.replace(".", "-")):
        raise ValueError("sandbox role must be a valid ClusterRole name")
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": {"name": SANDBOX_ROLEBINDING, "namespace": namespace, "labels": dict(labels)},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role},
        "subjects": [{"kind": "ServiceAccount", "name": sa_name, "namespace": sa_namespace}],
    }


def to_yaml_stream(docs: list[dict[str, Any]]) -> str:
    return yaml.safe_dump_all(docs, sort_keys=False)


def parse_stdout_receipt(text: str) -> str | None:
    begin = text.find(RECEIPT_STDOUT_BEGIN)
    end = text.find(RECEIPT_STDOUT_END, begin + 1)
    if begin < 0 or end < 0:
        return None
    return text[begin + len(RECEIPT_STDOUT_BEGIN) : end].strip()


class KubernetesRunner(SandboxRunnerBase):
    """Cluster-profile runner driven through ``kubectl`` (namespaces per sandbox)."""

    backend = "kubernetes"

    def __init__(
        self,
        *,
        home: Path,
        executor_id: str = "kubernetes",
        kubectl: str | None = None,
        context: str | None = None,
        runner_image: str | None = None,
        browser_image: str | None = None,
        runtime_class: str | None = None,
        hardened_runtime_class: str | None = None,
        node_selector: Mapping[str, str] | None = None,
        tolerations: Sequence[Mapping[str, Any]] | None = None,
        sandbox_role: str | None = None,
        service_account: str | None = None,
        rbac_wait_s: float = 60.0,
        kubeconfig: str | None = None,
        env_values: EnvValueSource | None = None,
        actor_credentials: ActorCredentialSource | None = None,
        rollout_timeout_s: float = 600.0,
        request_timeout_s: float = 10.0,
        receipt_log_bytes: int = 16 * 1024,
    ) -> None:
        super().__init__(
            home=home,
            executor_id=executor_id,
            env_values=env_values,
            actor_credentials=actor_credentials,
            receipt_log_bytes=receipt_log_bytes,
        )
        self.kubectl = kubectl or shutil.which("kubectl") or "kubectl"
        self.context = context
        self.kubeconfig = kubeconfig or None
        self.runner_image = runner_image or default_runner_image()
        self.browser_image = browser_image or default_browser_image()
        self.runtime_class = runtime_class or None
        self.hardened_runtime_class = hardened_runtime_class or None
        self.node_selector, self.tolerations = validate_placement(node_selector, tolerations)
        if bool(sandbox_role) != bool(service_account):
            raise ValueError("sandbox_role and service_account are configured together")
        if service_account:
            parse_service_account(service_account)
        self.sandbox_role = sandbox_role or None
        self.service_account = service_account or None
        self.rbac_wait_s = rbac_wait_s
        self.rollout_timeout_s = rollout_timeout_s
        self.request_timeout_s = request_timeout_s

    def runtime_class_for(self, profile: RunProfile) -> str | None:
        """RuntimeClass of a sandbox: the cluster profile uses ``runtime_class`` (None = the node
        default), the hardened profile requires the gVisor class and never falls back to runc."""
        if profile is RunProfile.CLUSTER:
            return self.runtime_class
        if profile is RunProfile.HARDENED:
            if not self.hardened_runtime_class:
                raise UnsupportedError(
                    "the hardened profile requires a gVisor RuntimeClass on the execution cluster; no runc fallback",
                    details={"remediation": "set worker.runner.kubernetes.hardenedRuntimeClassName to a gVisor class"},
                )
            return self.hardened_runtime_class
        raise UnsupportedError("KubernetesRunner only executes cluster-profile or hardened-profile manifests")

    # ------------------------------------------------------------------ kubectl
    async def _kubectl(
        self, args: list[str], *, input_bytes: bytes | None = None, timeout_s: float = 60.0, max_output: int = 8 << 20
    ) -> ProcResult:
        base = [self.kubectl, f"--request-timeout={int(self.request_timeout_s)}s"]
        if self.kubeconfig:
            base.append(f"--kubeconfig={self.kubeconfig}")
        if self.context:
            base.append(f"--context={self.context}")
        try:
            return await run_process(
                [*base, *args], input_bytes=input_bytes, timeout_s=timeout_s, env=minimal_env(), max_output=max_output
            )
        except FileNotFoundError:
            return ProcResult(
                argv=[*base, *args], returncode=127, stdout=b"", stderr=b"kubectl not found", duration_ms=0
            )

    async def preflight(self) -> list[CapabilityReport]:
        version = await self._kubectl(["version", "--output=json"], timeout_s=self.request_timeout_s + 10)
        if version.returncode == 127:
            return [
                CapabilityReport(
                    component="kubectl",
                    level=SupportLevel.BLOCKED,
                    detail="kubectl not found on PATH",
                    remediation="Install kubectl and configure a kubeconfig for a dedicated test cluster",
                )
            ]
        try:
            server = (json.loads(version.text() or "{}") or {}).get("serverVersion")
        except (ValueError, AttributeError):
            server = None
        if not server:
            reason = version.err_text(300) or ("timed out" if version.timed_out else f"exit {version.returncode}")
            return [
                CapabilityReport(
                    component="kubernetes-cluster",
                    level=SupportLevel.BLOCKED,
                    detail=f"no reachable Kubernetes cluster for the configured kubeconfig/context ({reason})",
                    remediation="Point KUBECONFIG/--context at a dedicated execution cluster (never production)",
                )
            ]
        reports = [
            CapabilityReport(
                component="kubernetes-cluster",
                level=SupportLevel.SUPPORTED,
                detail="cluster reachable",
                version=str(server.get("gitVersion", "")) or None,
            )
        ]
        can = await self._kubectl(["auth", "can-i", "create", "namespaces"], timeout_s=30)
        allowed = can.text().strip().lower() == "yes"
        reports.append(
            CapabilityReport(
                component="kubernetes-rbac",
                level=SupportLevel.SUPPORTED if allowed else SupportLevel.BLOCKED,
                detail="may create namespaces" if allowed else "not allowed to create namespaces",
                remediation=None if allowed else "Grant the launcher identity namespace/networkpolicy/job permissions",
            )
        )
        reports.append(
            CapabilityReport(
                component="kubernetes-networkpolicy",
                level=SupportLevel.EXPERIMENTAL,
                detail="NetworkPolicy isolation is enforced only if the cluster CNI implements it",
                remediation="Use a CNI with NetworkPolicy support (Calico, Cilium) and verify with the egress test",
            )
        )
        for component, runtime_class in (
            ("kubernetes-runtimeclass", self.runtime_class),
            ("kubernetes-hardened-runtimeclass", self.hardened_runtime_class),
        ):
            if not runtime_class:
                continue
            rc = await self._kubectl(["get", "runtimeclass", runtime_class, "-o", "name"], timeout_s=30)
            reports.append(
                CapabilityReport(
                    component=component,
                    level=SupportLevel.SUPPORTED if rc.ok else SupportLevel.BLOCKED,
                    detail=f"runtimeClass {runtime_class} {'present' if rc.ok else 'missing'}",
                    remediation=None if rc.ok else "Install the gVisor RuntimeClass on dedicated execution nodes",
                )
            )
        return reports

    # ------------------------------------------------------------------ provision
    async def provision(
        self, manifest: ApprovedLaunchManifest, lease: LeaseToken, *, snapshot_dir: Path | None = None
    ) -> RuntimeRef:
        m = manifest.manifest
        if m.held_services:
            raise UnsupportedError(
                "the cluster profile cannot hold services back for a composite fixture barrier (FP-06)",
                details={
                    "held_services": list(m.held_services),
                    "remediation": "run composite multi-store datasets on the local Docker runner",
                },
            )
        decision = validate_launch_manifest(m)
        if not decision.allowed:
            raise PolicyDeniedError(
                "launch manifest violates the sandbox policy",
                details={"violations": [v.model_dump() for v in decision.violations]},
            )
        runtime_class = self.runtime_class_for(m.runtime.profile)
        if m.runtime.allow_egress:
            raise PolicyDeniedError("execution egress allowlists are not supported by the cluster profile")
        if any(s.build_context_ref for s in m.services) or any(not s.image for s in m.services):
            raise UnsupportedError("the cluster profile runs prebuilt pinned images only")
        now = utcnow()
        if lease.expires_at <= now:
            raise ConflictError("lease expired before provisioning", details={"lease_id": lease.lease_id})
        reports = await self.preflight()
        blocked = [r for r in reports if r.level is SupportLevel.BLOCKED]
        if blocked:
            raise BackendUnavailableError(
                "Kubernetes cluster is not usable for sandboxes: "
                + "; ".join(f"{r.component}: {r.detail}" for r in blocked),
                details={"blocked": [r.model_dump() for r in blocked]},
            )
        runtime_id = new_id()
        expires_at = now + timedelta(seconds=m.runtime.ttl_seconds)
        ns = namespace_name(runtime_id)
        record = SandboxRecord(
            runtime_id=runtime_id,
            run_id=m.run_id,
            project_id=m.project_id,
            executor_id=self.executor_id,
            backend=self.backend,
            manifest=m,
            lease=lease,
            created_at=now,
            expires_at=expires_at,
            project_name=project_name(runtime_id),
            network_name=ns,
        )
        write_record(self.home, record)
        started = time.monotonic()
        try:
            docs = render_kubernetes_manifests(
                m,
                runtime_id=runtime_id,
                executor_id=self.executor_id,
                expires_at=expires_at,
                env=self.env,
                lease_id=lease.lease_id,
                runtime_class=runtime_class,
                node_selector=self.node_selector,
                tolerations=self.tolerations,
            )
            if self.sandbox_role and self.service_account:
                docs = await self._bind_sandbox_role(docs)
            applied = await self._kubectl(
                ["apply", "-f", "-"], input_bytes=to_yaml_stream(docs).encode("utf-8"), timeout_s=120
            )
            if not applied.ok:
                raise BackendUnavailableError("kubectl apply failed", details={"stderr_tail": applied.err_text(500)})
            rollouts = await asyncio.gather(
                *(
                    self._kubectl(
                        [
                            "rollout",
                            "status",
                            f"deployment/{s.name}",
                            "-n",
                            ns,
                            f"--timeout={int(self.rollout_timeout_s)}s",
                        ],
                        timeout_s=self.rollout_timeout_s + 30,
                    )
                    for s in m.services
                )
            )
            health = {
                s.name: {"healthy": r.ok, "kind": s.healthcheck.kind.value}
                for s, r in zip(m.services, rollouts, strict=True)
            }
            record.health = health
            record.status = SandboxState.READY if all(r.ok for r in rollouts) else SandboxState.UNHEALTHY
            record.endpoints = self.http_base_urls(record)
            write_record(self.home, record)
        except BaseException:
            await asyncio.shield(self.cleanup(runtime_id, "provision_failed"))
            raise
        return RuntimeRef(
            runtime_id=runtime_id,
            run_id=m.run_id,
            status=record.status,
            network_name=ns,
            endpoints=record.endpoints,
            expires_at=expires_at,
            resource_usage={
                "cpu_cores": m.runtime.cpu_cores,
                "memory_mib": m.runtime.memory_mib,
                "disk_mib": m.runtime.disk_mib,
                "disk_enforced": True,
                "startup_seconds": round(time.monotonic() - started, 3),
                "health": record.health,
            },
            executor_id=self.executor_id,
        )

    async def _bind_sandbox_role(self, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Create the Namespace with the RoleBinding of the sandbox role to the worker, wait until the
        binding is effective and return the remaining documents (applied with that binding)."""
        assert self.sandbox_role and self.service_account
        namespace = docs[0]
        ns = namespace["metadata"]["name"]
        binding = render_sandbox_rolebinding(
            namespace=ns,
            role=self.sandbox_role,
            service_account=self.service_account,
            labels=namespace["metadata"]["labels"],
        )
        created = await self._kubectl(
            ["create", "-f", "-"], input_bytes=to_yaml_stream([namespace, binding]).encode("utf-8"), timeout_s=120
        )
        if not created.ok:
            raise BackendUnavailableError(
                "could not create the sandbox namespace and its role binding",
                details={"stderr_tail": created.err_text(500)},
            )
        deadline = time.monotonic() + self.rbac_wait_s
        while True:
            can = await self._kubectl(["auth", "can-i", "create", "deployments.apps", "-n", ns], timeout_s=30)
            if can.text().strip().lower() == "yes":
                return docs[1:]
            if time.monotonic() >= deadline:
                raise BackendUnavailableError(
                    "the sandbox role binding did not take effect",
                    details={"namespace": ns, "role": self.sandbox_role, "waited_s": self.rbac_wait_s},
                )
            await asyncio.sleep(min(0.5, max(0.05, deadline - time.monotonic())))

    # ------------------------------------------------------------------ primitives
    async def _exec_service(
        self,
        record: SandboxRecord,
        service: str,
        argv: list[str],
        *,
        timeout_s: float,
        input_bytes: bytes | None = None,
        workdir: str | None = None,
        max_output: int = 1024 * 1024,
        env: Mapping[str, str] | None = None,
    ) -> ProcResult:
        args = ["exec", "-n", record.network_name]
        if input_bytes is not None:
            args.append("-i")
        args += [f"deployment/{service}", "-c", service, "--"]
        if env:
            # kubectl exec has no --env: env(1) sets the literal flags for this command only.
            args += ["env", *(f"{key}={value}" for key, value in sorted(env.items()))]
        if workdir:
            # Constant script; the directory and argv are positional parameters (no interpolation).
            args += ["sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", workdir]
        return await self._kubectl([*args, *argv], input_bytes=input_bytes, timeout_s=timeout_s, max_output=max_output)

    async def _container_workdir(self, record: SandboxRecord, service: str) -> str:
        res = await self._exec_service(record, service, ["pwd"], timeout_s=30)
        return (res.text().strip() if res.ok else "") or "/"

    async def _running_services(self, record: SandboxRecord) -> set[str]:
        res = await self._kubectl(["get", "deployments", "-n", record.network_name, "-o", "json"], timeout_s=60)
        if not res.ok:
            return set()
        try:
            items = json.loads(res.text()).get("items", [])
        except ValueError:
            return set()
        return {
            item["metadata"]["name"] for item in items if int((item.get("status") or {}).get("readyReplicas") or 0) >= 1
        }

    async def _runner_segment(
        self,
        record: SandboxRecord,
        seg_plan: ExecutablePlan,
        context: SandboxContext,
        remaining_s: float,
        limits: ExecutionLimits,
    ) -> ExecutionReceipt:
        started = utcnow()
        n_actions = len(seg_plan.setup) + len(seg_plan.actions) + len(seg_plan.observe)
        seq = self._next_seq(record)
        name = f"bc-exec-{seq}-{secrets.token_hex(2)}"
        ns = record.network_name
        base = runtime_labels(
            record.manifest,
            runtime_id=record.runtime_id,
            executor_id=self.executor_id,
            expires_at=record.expires_at,
            lease_id=record.lease.lease_id if record.lease else None,
        )
        secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(base, **{LABEL_ROLE: ROLE_EXECUTOR})},
            "type": "Opaque",
            "stringData": {"plan.json": seg_plan.model_dump_json(), "context.json": context.model_dump_json()},
        }
        job = render_executor_job(
            namespace=ns,
            name=name,
            image=self.runner_image,
            labels=base,
            secret_name=name,
            deadline_s=int(remaining_s) + 10,
            runtime_class=self.runtime_class_for(record.manifest.runtime.profile),
            node_selector=self.node_selector,
            tolerations=self.tolerations,
        )

        def fail(error: str, *, timed_out: bool = False) -> ExecutionReceipt:
            return infra_error_receipt(
                run_id=context.run_id,
                runtime_id=record.runtime_id,
                candidate_hash=context.candidate_hash,
                errors=[error],
                started_at=started,
                total_actions=n_actions,
                timed_out=timed_out,
            )

        try:
            applied = await self._kubectl(
                ["apply", "-f", "-"], input_bytes=to_yaml_stream([secret, *job]).encode("utf-8"), timeout_s=60
            )
            if not applied.ok:
                return fail("executor_job_create_failed")
            deadline = time.monotonic() + remaining_s + 30
            finished = False
            while time.monotonic() < deadline:
                status = await self._kubectl(["get", "job", name, "-n", ns, "-o", "json"], timeout_s=30)
                if status.ok:
                    st = (json.loads(status.text()) or {}).get("status") or {}
                    if st.get("succeeded") or st.get("failed"):
                        finished = True
                        break
                await asyncio.sleep(1.0)
            if not finished:
                return fail("executor_timeout", timed_out=True)
            logs = await self._kubectl(
                ["logs", f"job/{name}", "-n", ns, f"--limit-bytes={limits.max_output_bytes * 4 + 4096}"],
                timeout_s=60,
                max_output=limits.max_output_bytes * 4 + 65536,
            )
            payload = parse_stdout_receipt(logs.text()) if logs.ok else None
            if payload is None:
                return fail("executor_receipt_missing")
            try:
                part = ExecutionReceipt.model_validate_json(payload)
            except ValueError:
                return fail("executor_receipt_invalid")
            if part.run_id != context.run_id or part.runtime_id != record.runtime_id:
                return fail("executor_receipt_mismatch")
            return part
        finally:
            await self._kubectl(
                [
                    "delete",
                    "job",
                    name,
                    "secret",
                    name,
                    "-n",
                    ns,
                    "--ignore-not-found",
                    "--wait=false",
                    "--cascade=background",
                ],
                timeout_s=60,
            )

    async def _ui_segment(
        self, record: SandboxRecord, segment: Segment, remaining_s: float, run_id: str, candidate_hash: str | None
    ) -> ExecutionReceipt:
        # The browser-runner contract returns results as files in /out, which cannot be retrieved
        # from a completed Kubernetes Job; the cluster profile therefore reports UI as unavailable.
        return self.ui_unavailable(
            record,
            segment,
            "browser_unsupported_in_cluster_profile",
            run_id=run_id,
            candidate_hash=candidate_hash,
            started=utcnow(),
        )

    async def collect_logs(self, runtime_id: str, *, max_bytes: int = 65536) -> dict[str, str]:
        try:
            record = self._record(runtime_id)
        except Exception:
            return {}
        logs: dict[str, str] = {}
        for svc in record.manifest.services:
            res = await self._kubectl(
                [
                    "logs",
                    f"deployment/{svc.name}",
                    "-n",
                    record.network_name,
                    "--tail=5000",
                    f"--limit-bytes={max_bytes * 4}",
                ],
                timeout_s=60,
                max_output=max_bytes * 8,
            )
            logs[svc.name] = self._redact(record, tail_excerpt(res.stdout + res.stderr, max_bytes))
        return logs

    # ------------------------------------------------------------------ cleanup / reaper
    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt:
        started = time.monotonic()
        ns = namespace_name(runtime_id)
        errors: list[str] = []
        removed: list[str] = []
        deleted = await self._kubectl(
            ["delete", "namespace", ns, "--ignore-not-found", "--wait=true", "--timeout=120s"], timeout_s=180
        )
        if deleted.returncode == 127:
            errors.append("kubectl_missing:manual_cleanup_required")
        elif not deleted.ok:
            errors.append("namespace_delete_failed")
        else:
            check = await self._kubectl(["get", "namespace", ns, "--ignore-not-found", "-o", "name"], timeout_s=60)
            if check.ok and check.text().strip():
                errors.append("namespace_still_terminating")
            else:
                removed.append(f"namespace:{ns}")
        directory = sandbox_dir(self.home, runtime_id)
        if directory.exists():
            for child in directory.iterdir():
                if child.name in ("logs", "cleanup.json"):
                    continue
                try:
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
                except OSError:
                    errors.append(f"local_state_remove_failed:{child.name}")
            write_tombstone(
                directory,
                {
                    "runtime_id": runtime_id,
                    "reason": reason,
                    "cleaned": not errors,
                    "errors": errors,
                    "at": datetime.now(UTC).isoformat(),
                },
            )
        self._forget(runtime_id)
        return CleanupReceipt(
            runtime_id=runtime_id,
            cleaned=not errors,
            removed=removed,
            errors=errors,
            duration_ms=int((time.monotonic() - started) * 1000),
            reason=reason,
        )

    async def _extend_expiry(self, record: SandboxRecord, expires_at: datetime) -> None:
        """Overwrite the namespace's expiry label and annotation (the reaper reads the annotation)."""
        epoch = str(epoch_seconds(expires_at))
        ns = record.network_name
        for args in (
            ["label", "--overwrite", "namespace", ns, f"{LABEL_EXPIRES_AT}={label_value(epoch)}"],
            ["annotate", "--overwrite", "namespace", ns, f"{LABEL_EXPIRES_AT}-full={epoch}"],
        ):
            res = await self._kubectl(args, timeout_s=60)
            if not res.ok:
                raise BackendUnavailableError(
                    "could not record the renewed sandbox expiry",
                    details={"runtime_id": record.runtime_id, "exit_code": res.returncode},
                )

    async def reap_expired(self, *, now: datetime | None = None) -> list[CleanupReceipt]:
        moment = now or utcnow()
        expired: set[str] = set()
        res = await self._kubectl(
            ["get", "namespaces", "-l", f"{LABEL_EXECUTOR_ID}={label_value(self.executor_id)}", "-o", "json"],
            timeout_s=60,
        )
        if res.ok:
            try:
                items = json.loads(res.text()).get("items", [])
            except ValueError:
                items = []
            for item in items:
                annotations = (item.get("metadata") or {}).get("annotations") or {}
                rid = annotations.get(f"{LABEL_RUNTIME_ID}-full")
                exp = annotations.get(f"{LABEL_EXPIRES_AT}-full", "")
                if rid and exp.isdigit() and from_epoch_seconds(exp) <= moment:
                    expired.add(rid)
        for record in list_records(self.home):
            if (
                record.executor_id == self.executor_id
                and record.backend == self.backend
                and record.expires_at <= moment
            ):
                expired.add(record.runtime_id)
        return [await self.cleanup(rid, "ttl_expired") for rid in sorted(expired)]
