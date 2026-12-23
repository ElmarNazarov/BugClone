# SPDX-License-Identifier: Apache-2.0
"""Policy compiler (FR-11, T-05, TH-02/03/04, §6.3).

* :func:`validate_compose_policy` / :func:`analyze_compose` inspect a user-provided Docker Compose
  document and reject every feature that can break out of the sandbox (privileged containers, the
  Docker socket, host paths, host namespaces, extra capabilities, devices, weakened security options,
  sysctls, published ports, external networks/volumes, build contexts or env files escaping the
  snapshot, credential propagation from the host environment ...). Missing resource limits are
  auto-filled and floating ``latest`` tags produce warnings.
* :func:`compile_launch_manifest` turns an :class:`AppSpec` into the only thing a runner accepts: a
  :class:`LaunchManifest` with resource limits from the :class:`ProjectPolicy`, an isolated network,
  ownership labels and an expiry, together with the :class:`PolicyDecision`.
* :func:`validate_launch_manifest` re-checks a manifest right before provisioning (defense in depth).

Messages never echo host paths, environment values or other user-provided payloads.
"""

from __future__ import annotations

import ipaddress
import posixpath
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, RunProfile
from bugclone_domain.models.app import (
    AppSpec,
    LaunchManifest,
    PolicyDecision,
    PolicyViolation,
    RuntimeSpec,
    ServiceSpec,
)
from bugclone_domain.models.common import ResourceLimits
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_runner.constants import (
    HARDENED_OCI_RUNTIME,
    LABEL_EXPIRES_AT,
    LABEL_MANIFEST_ID,
    LABEL_OCI_RUNTIME,
    LABEL_POLICY_VERSION,
    LABEL_PREFIX,
    LABEL_PROFILE,
    LABEL_PROJECT_ID,
    LABEL_RUN_ID,
    LABEL_TTL_SECONDS,
    RESERVED_LABEL_PREFIXES,
)
from bugclone_runner.naming import epoch_seconds

POLICY_VERSION = "1"


class PolicyRule(StrEnum):
    """Typed policy violation codes (``PolicyViolation.rule``)."""

    # --- compose denials (T-05)
    INVALID_COMPOSE = "invalid_compose"
    PRIVILEGED = "privileged"
    DOCKER_SOCKET = "docker_socket"
    HOST_BIND_MOUNT = "host_bind_mount"
    HOST_NETWORK = "host_network"
    HOST_PID = "host_pid"
    HOST_IPC = "host_ipc"
    HOST_UTS = "host_uts"
    HOST_USERNS = "host_userns"
    HOST_CGROUP = "host_cgroup"
    SHARED_NAMESPACE = "shared_namespace"
    CAP_ADD = "cap_add"
    DEVICES = "devices"
    SECURITY_OPT = "security_opt"
    SYSCTLS = "sysctls"
    PUBLISHED_PORTS = "published_ports"
    EXTERNAL_NETWORK = "external_network"
    NETWORK_DRIVER = "network_driver"
    EXTERNAL_VOLUME = "external_volume"
    VOLUMES_FROM = "volumes_from"
    EXTERNAL_LINK = "external_link"
    BUILD_CONTEXT_ESCAPE = "build_context_escape"
    BUILD_PRIVILEGE = "build_privilege"
    ENV_FILE_ESCAPE = "env_file_escape"
    FILE_REFERENCE_ESCAPE = "file_reference_escape"
    CREDENTIAL_PROPAGATION = "credential_propagation"
    HOST_GATEWAY = "host_gateway"
    LOGGING_DRIVER = "logging_driver"
    LABEL_SPOOFING = "label_spoofing"
    OCI_RUNTIME = "oci_runtime"
    RESOURCE_SAFETY = "resource_safety"
    # --- compose warnings (auto-fixed or advisory)
    MISSING_RESOURCE_LIMITS = "missing_resource_limits"
    FLOATING_TAG = "floating_tag"
    CONTAINER_NAME = "container_name"
    # --- launch manifest compilation
    PROFILE_NOT_ALLOWED = "profile_not_allowed"
    HARDENED_REQUIRED = "hardened_required"
    ISOLATION_DOWNGRADE = "isolation_downgrade"
    EGRESS_NOT_APPROVED = "egress_not_approved"
    EGRESS_TARGET_FORBIDDEN = "egress_target_forbidden"
    SERVICE_SOURCE_MISSING = "service_source_missing"
    DUPLICATE_SERVICE = "duplicate_service"
    UNKNOWN_SERVICE = "unknown_service"
    CLUSTER_BUILD_UNSUPPORTED = "cluster_build_unsupported"
    NETWORK_NOT_ISOLATED = "network_not_isolated"
    RESERVED_LABEL_MISSING = "reserved_label_missing"
    FAULT_PROXY_INVALID = "fault_proxy_invalid"
    COMPOSITE_STORE_DEPENDENCY = "composite_store_dependency"


WARNING_RULES: frozenset[PolicyRule] = frozenset(
    {PolicyRule.MISSING_RESOURCE_LIMITS, PolicyRule.FLOATING_TAG, PolicyRule.CONTAINER_NAME}
)


class ComposePolicyReport(BaseModel):
    """Full result of :func:`analyze_compose`: the decision, advisory warnings and the normalized
    compose document (resource limits auto-filled, fixed container names removed)."""

    decision: PolicyDecision
    warnings: list[PolicyViolation] = Field(default_factory=list)
    normalized: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------------------------------ helpers
_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_INTERPOLATION = re.compile(r"\$\{?[A-Za-z_]")
_URL_LIKE = re.compile(r"^(?:[a-z][a-z0-9+.\-]*://|git@|github\.com/|gitlab\.com/)", re.IGNORECASE)
_SOCKET_MARKERS = ("docker.sock", "docker_engine", "containerd.sock", "crio.sock", "podman.sock", "/run/docker")
_ALLOWED_SECURITY_OPTS = {"no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"}
_ALLOWED_LOG_DRIVERS = {"json-file", "local", "none"}
_ALLOWED_OCI_RUNTIMES = {"runc", "io.containerd.runc.v2", HARDENED_OCI_RUNTIME}
_ALLOWED_NETWORK_DRIVERS = {"bridge"}
_FORBIDDEN_EGRESS_HOSTS = {"localhost", "metadata.google.internal", "metadata", "host.docker.internal"}


def _violation(rule: PolicyRule, field: str, message: str) -> PolicyViolation:
    return PolicyViolation(rule=rule.value, field=field, message=message)


def _is_host_path(source: str) -> bool:
    s = source.strip()
    return (
        s.startswith(("/", "\\", ".", "~"))
        or bool(_DRIVE_PATH.match(s))
        or bool(_INTERPOLATION.search(s))
        or "/" in s
        or "\\" in s
    )


def _mentions_socket(value: str) -> bool:
    lowered = value.lower().replace("\\", "/")
    return any(marker in lowered for marker in _SOCKET_MARKERS)


def escapes_snapshot(path: str, base: str = ".") -> bool:
    """True when ``path`` (relative to ``base`` inside the snapshot) leaves the snapshot root.

    Absolute paths, home-relative paths, drive letters, environment interpolation and remote
    (URL / git) references are all treated as escaping.
    """
    raw = path.strip()
    if not raw:
        return True
    if (
        raw.startswith(("/", "\\", "~"))
        or _DRIVE_PATH.match(raw)
        or _INTERPOLATION.search(raw)
        or _URL_LIKE.match(raw)
        or "\x00" in raw
    ):
        return True
    joined = posixpath.normpath(posixpath.join(base.replace("\\", "/") or ".", raw.replace("\\", "/")))
    return joined == ".." or joined.startswith("../") or joined.startswith("/")


def is_floating_image(image: str) -> bool:
    """``latest`` or an untagged, undigested reference."""
    ref = image.strip()
    if "@sha256:" in ref:
        return False
    last = ref.rsplit("/", 1)[-1]
    if ":" not in last:
        return True
    return last.rsplit(":", 1)[1] == "latest"


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _mib_to_compose(mib: int) -> str:
    return f"{mib}m"


# ------------------------------------------------------------------------------------------ compose
class _ComposeChecker:
    def __init__(
        self, compose: dict[str, Any], compose_dir: str, limits: ResourceLimits, allow_reserved_labels: bool
    ) -> None:
        self.compose = compose
        self.compose_dir = compose_dir
        self.limits = limits
        self.allow_reserved_labels = allow_reserved_labels
        self.violations: list[PolicyViolation] = []
        self.warnings: list[PolicyViolation] = []
        self.normalized: dict[str, Any] = _deep_copy(compose)

    def deny(self, rule: PolicyRule, field: str, message: str) -> None:
        self.violations.append(_violation(rule, field, message))

    def warn(self, rule: PolicyRule, field: str, message: str) -> None:
        self.warnings.append(_violation(rule, field, message))

    # ---------------------------------------------------------------- top level
    def run(self) -> None:
        services = self.compose.get("services")
        if not isinstance(services, dict) or not services:
            self.deny(PolicyRule.INVALID_COMPOSE, "services", "compose document must define a non-empty services map")
            return
        self._check_networks()
        self._check_volumes()
        self._check_file_refs("secrets")
        self._check_file_refs("configs")
        self._check_include()
        for name, svc in services.items():
            field = f"services.{name}"
            if not isinstance(svc, dict):
                self.deny(PolicyRule.INVALID_COMPOSE, field, "service definition must be a mapping")
                continue
            self._check_service(str(name), svc, field)

    def _check_networks(self) -> None:
        networks = self.compose.get("networks") or {}
        if not isinstance(networks, dict):
            self.deny(PolicyRule.INVALID_COMPOSE, "networks", "networks must be a mapping")
            return
        for net_name, net in networks.items():
            field = f"networks.{net_name}"
            if not isinstance(net, dict):
                continue
            if net.get("external"):
                self.deny(PolicyRule.EXTERNAL_NETWORK, field, "external networks join the sandbox to foreign networks")
            driver = net.get("driver")
            if driver is not None and str(driver) not in _ALLOWED_NETWORK_DRIVERS:
                self.deny(PolicyRule.NETWORK_DRIVER, f"{field}.driver", "only the bridge network driver is allowed")
            if net.get("driver_opts"):
                self.deny(PolicyRule.NETWORK_DRIVER, f"{field}.driver_opts", "network driver options are not allowed")
            self._check_labels(net.get("labels"), f"{field}.labels")

    def _check_volumes(self) -> None:
        volumes = self.compose.get("volumes") or {}
        if not isinstance(volumes, dict):
            self.deny(PolicyRule.INVALID_COMPOSE, "volumes", "volumes must be a mapping")
            return
        for vol_name, vol in volumes.items():
            field = f"volumes.{vol_name}"
            if not isinstance(vol, dict):
                continue
            if vol.get("external"):
                self.deny(PolicyRule.EXTERNAL_VOLUME, field, "external volumes share data across sandboxes")
            driver = vol.get("driver")
            if driver is not None and str(driver) != "local":
                self.deny(PolicyRule.EXTERNAL_VOLUME, f"{field}.driver", "only the local volume driver is allowed")
            opts = vol.get("driver_opts") or {}
            if isinstance(opts, dict) and opts:
                joined = " ".join(f"{k}={v}" for k, v in opts.items()).lower()
                if "bind" in joined or "device" in opts:
                    self.deny(
                        PolicyRule.HOST_BIND_MOUNT, f"{field}.driver_opts", "volume driver options bind a host path"
                    )
                else:
                    self.deny(
                        PolicyRule.EXTERNAL_VOLUME, f"{field}.driver_opts", "volume driver options are not allowed"
                    )
            self._check_labels(vol.get("labels"), f"{field}.labels")

    def _check_file_refs(self, section: str) -> None:
        entries = self.compose.get(section) or {}
        if not isinstance(entries, dict):
            return
        for key, entry in entries.items():
            field = f"{section}.{key}"
            if not isinstance(entry, dict):
                continue
            if "file" in entry and escapes_snapshot(str(entry["file"]), self.compose_dir):
                self.deny(
                    PolicyRule.FILE_REFERENCE_ESCAPE, f"{field}.file", f"{section} file must stay inside the snapshot"
                )
            if "environment" in entry:
                self.deny(
                    PolicyRule.CREDENTIAL_PROPAGATION,
                    f"{field}.environment",
                    f"{section} sourced from the host environment propagate host credentials",
                )
            if entry.get("external"):
                self.deny(PolicyRule.CREDENTIAL_PROPAGATION, field, f"external {section} come from the host")

    def _check_include(self) -> None:
        for idx, item in enumerate(_as_list(self.compose.get("include"))):
            paths: list[Any] = []
            if isinstance(item, str):
                paths = [item]
            elif isinstance(item, dict):
                paths = [*_as_list(item.get("path")), *_as_list(item.get("env_file"))]
                if item.get("project_directory") is not None:
                    paths.append(item["project_directory"])
            for p in paths:
                if escapes_snapshot(str(p), self.compose_dir):
                    self.deny(
                        PolicyRule.FILE_REFERENCE_ESCAPE,
                        f"include[{idx}]",
                        "included files must stay inside the snapshot",
                    )

    def _check_labels(self, labels: Any, field: str) -> None:
        if self.allow_reserved_labels:
            return
        keys: list[str] = []
        if isinstance(labels, dict):
            keys = [str(k) for k in labels]
        elif isinstance(labels, list):
            keys = [str(item).split("=", 1)[0] for item in labels]
        for key in keys:
            if key.startswith(RESERVED_LABEL_PREFIXES):
                self.deny(
                    PolicyRule.LABEL_SPOOFING,
                    field,
                    "org.bugclone.* and io.bugclone.* labels are reserved for the launcher",
                )

    # ---------------------------------------------------------------- services
    def _check_service(self, name: str, svc: dict[str, Any], field: str) -> None:
        normalized_svc = self.normalized["services"][name]
        if svc.get("privileged"):
            self.deny(PolicyRule.PRIVILEGED, f"{field}.privileged", "privileged containers are never allowed")
        self._check_namespace(svc, field)
        if svc.get("cap_add"):
            self.deny(PolicyRule.CAP_ADD, f"{field}.cap_add", "adding Linux capabilities is not allowed")
        for key in ("devices", "device_cgroup_rules", "gpus"):
            if svc.get(key):
                self.deny(PolicyRule.DEVICES, f"{field}.{key}", "host devices are not allowed")
        deploy = svc.get("deploy")
        resources = deploy.get("resources") if isinstance(deploy, dict) else None
        reservations = resources.get("reservations") if isinstance(resources, dict) else None
        if isinstance(reservations, dict) and reservations.get("devices"):
            self.deny(
                PolicyRule.DEVICES, f"{field}.deploy.resources.reservations.devices", "host devices are not allowed"
            )
        self._check_security_opt(svc.get("security_opt"), f"{field}.security_opt")
        if svc.get("sysctls"):
            self.deny(PolicyRule.SYSCTLS, f"{field}.sysctls", "kernel sysctls are not allowed")
        if svc.get("ports"):
            self.deny(PolicyRule.PUBLISHED_PORTS, f"{field}.ports", "published host ports are not allowed (use expose)")
        if svc.get("volumes_from"):
            self.deny(
                PolicyRule.VOLUMES_FROM, f"{field}.volumes_from", "sharing volumes from other containers is not allowed"
            )
        if svc.get("external_links"):
            self.deny(PolicyRule.EXTERNAL_LINK, f"{field}.external_links", "links to containers outside the sandbox")
        for idx, mount in enumerate(_as_list(svc.get("volumes"))):
            self._check_mount(mount, f"{field}.volumes[{idx}]")
        self._check_build(svc.get("build"), f"{field}.build")
        for idx, env_file in enumerate(_as_list(svc.get("env_file"))):
            path = env_file.get("path") if isinstance(env_file, dict) else env_file
            if path is None or escapes_snapshot(str(path), self.compose_dir):
                self.deny(
                    PolicyRule.ENV_FILE_ESCAPE, f"{field}.env_file[{idx}]", "env_file must stay inside the snapshot"
                )
        self._check_environment(svc.get("environment"), f"{field}.environment")
        for idx, host in enumerate(_as_list(svc.get("extra_hosts"))):
            text = str(host if not isinstance(host, dict) else " ".join(str(v) for v in host.values())).lower()
            if "host-gateway" in text or "host.docker.internal" in text:
                self.deny(
                    PolicyRule.HOST_GATEWAY, f"{field}.extra_hosts[{idx}]", "routes to the Docker host are not allowed"
                )
        if isinstance(svc.get("extra_hosts"), dict):
            for key, value in svc["extra_hosts"].items():
                # same check as a list entry "name:address": the host alias may be the key
                entry = f"{key}:{value}".lower()
                if "host-gateway" in entry or "host.docker.internal" in entry:
                    self.deny(
                        PolicyRule.HOST_GATEWAY,
                        f"{field}.extra_hosts.{key}",
                        "routes to the Docker host are not allowed",
                    )
        logging_cfg = svc.get("logging")
        if isinstance(logging_cfg, dict) and logging_cfg.get("driver") is not None:
            if str(logging_cfg["driver"]) not in _ALLOWED_LOG_DRIVERS:
                self.deny(PolicyRule.LOGGING_DRIVER, f"{field}.logging.driver", "remote log drivers exfiltrate data")
        self._check_labels(svc.get("labels"), f"{field}.labels")
        runtime = svc.get("runtime")
        if runtime is not None and str(runtime) not in _ALLOWED_OCI_RUNTIMES:
            self.deny(PolicyRule.OCI_RUNTIME, f"{field}.runtime", "only runc or runsc OCI runtimes are allowed")
        if svc.get("oom_kill_disable"):
            self.deny(
                PolicyRule.RESOURCE_SAFETY, f"{field}.oom_kill_disable", "disabling the OOM killer is not allowed"
            )
        if svc.get("cgroup_parent"):
            self.deny(PolicyRule.RESOURCE_SAFETY, f"{field}.cgroup_parent", "custom cgroup parents are not allowed")
        extends = svc.get("extends")
        if (
            isinstance(extends, dict)
            and extends.get("file")
            and escapes_snapshot(str(extends["file"]), self.compose_dir)
        ):
            self.deny(
                PolicyRule.FILE_REFERENCE_ESCAPE,
                f"{field}.extends.file",
                "extended files must stay inside the snapshot",
            )
        image = svc.get("image")
        if isinstance(image, str) and is_floating_image(image):
            self.warn(PolicyRule.FLOATING_TAG, f"{field}.image", "floating image tag; pin a version or digest")
        if svc.get("container_name"):
            self.warn(PolicyRule.CONTAINER_NAME, f"{field}.container_name", "fixed container names were removed")
            normalized_svc.pop("container_name", None)
        self._fill_limits(svc, normalized_svc, field)

    def _check_namespace(self, svc: dict[str, Any], field: str) -> None:
        mode = svc.get("network_mode")
        if mode is not None:
            m = str(mode).strip().lower()
            if m == "host":
                self.deny(PolicyRule.HOST_NETWORK, f"{field}.network_mode", "host networking is never allowed")
            elif m.startswith("container:"):
                self.deny(PolicyRule.SHARED_NAMESPACE, f"{field}.network_mode", "joining another container's network")
            elif m == "bridge" or m == "default":
                self.deny(PolicyRule.EXTERNAL_NETWORK, f"{field}.network_mode", "the default bridge network has egress")
            elif not (m == "none" or m.startswith("service:")):
                self.deny(PolicyRule.EXTERNAL_NETWORK, f"{field}.network_mode", "unsupported network mode")
        for key, rule in (
            ("pid", PolicyRule.HOST_PID),
            ("ipc", PolicyRule.HOST_IPC),
            ("uts", PolicyRule.HOST_UTS),
            ("userns_mode", PolicyRule.HOST_USERNS),
            ("cgroup", PolicyRule.HOST_CGROUP),
        ):
            value = svc.get(key)
            if value is None:
                continue
            v = str(value).strip().lower()
            if v == "host":
                self.deny(rule, f"{field}.{key}", f"host {key} namespace is never allowed")
            elif v.startswith("container:"):
                self.deny(PolicyRule.SHARED_NAMESPACE, f"{field}.{key}", "sharing another container's namespace")

    def _check_security_opt(self, opts: Any, field: str) -> None:
        for idx, opt in enumerate(_as_list(opts)):
            text = str(opt).strip()
            lowered = text.lower().replace(" ", "")
            if lowered in _ALLOWED_SECURITY_OPTS:
                continue
            if "unconfined" in lowered or "disable" in lowered:
                self.deny(
                    PolicyRule.SECURITY_OPT, f"{field}[{idx}]", "unconfined/disabled security profiles are not allowed"
                )
            elif lowered.startswith("no-new-privileges"):
                self.deny(PolicyRule.SECURITY_OPT, f"{field}[{idx}]", "no-new-privileges may not be turned off")
            else:
                self.deny(PolicyRule.SECURITY_OPT, f"{field}[{idx}]", "custom security profiles are not allowed")

    def _check_mount(self, mount: Any, field: str) -> None:
        if isinstance(mount, str):
            text = mount.strip()
            if _mentions_socket(text):
                self.deny(PolicyRule.DOCKER_SOCKET, field, "container engine sockets are never mounted")
                return
            if _DRIVE_PATH.match(text):
                self.deny(PolicyRule.HOST_BIND_MOUNT, field, "host paths are never mounted")
                return
            if ":" not in text:
                return  # anonymous volume: container path only
            source = text.split(":", 1)[0]
            if _is_host_path(source):
                self.deny(PolicyRule.HOST_BIND_MOUNT, field, "host paths are never mounted")
            return
        if not isinstance(mount, dict):
            self.deny(PolicyRule.INVALID_COMPOSE, field, "unsupported volume syntax")
            return
        mtype = str(mount.get("type") or "volume").lower()
        source = str(mount.get("source") or "")
        target = str(mount.get("target") or "")
        if _mentions_socket(source) or _mentions_socket(target) or mtype == "npipe":
            self.deny(PolicyRule.DOCKER_SOCKET, field, "container engine sockets are never mounted")
            return
        if mtype == "bind":
            self.deny(PolicyRule.HOST_BIND_MOUNT, field, "bind mounts of host paths are never allowed")
        elif mtype == "volume":
            if source and _is_host_path(source):
                self.deny(PolicyRule.HOST_BIND_MOUNT, field, "host paths are never mounted")
        elif mtype != "tmpfs":
            self.deny(PolicyRule.HOST_BIND_MOUNT, field, f"mount type {mtype!r} is not allowed")

    def _check_build(self, build: Any, field: str) -> None:
        if build is None:
            return
        if isinstance(build, str):
            if escapes_snapshot(build, self.compose_dir):
                self.deny(PolicyRule.BUILD_CONTEXT_ESCAPE, field, "build context must stay inside the snapshot")
            return
        if not isinstance(build, dict):
            self.deny(PolicyRule.INVALID_COMPOSE, field, "unsupported build syntax")
            return
        context = str(build.get("context", "."))
        if escapes_snapshot(context, self.compose_dir):
            self.deny(
                PolicyRule.BUILD_CONTEXT_ESCAPE, f"{field}.context", "build context must stay inside the snapshot"
            )
        dockerfile = build.get("dockerfile")
        if dockerfile is not None:
            base = posixpath.join(self.compose_dir.replace("\\", "/"), context.replace("\\", "/"))
            if escapes_snapshot(str(dockerfile), base):
                self.deny(
                    PolicyRule.BUILD_CONTEXT_ESCAPE, f"{field}.dockerfile", "Dockerfile must stay inside the snapshot"
                )
        if build.get("dockerfile_inline") is not None and _mentions_socket(str(build["dockerfile_inline"])):
            self.deny(
                PolicyRule.DOCKER_SOCKET, f"{field}.dockerfile_inline", "build references a container engine socket"
            )
        extra = build.get("additional_contexts") or {}
        items = extra.items() if isinstance(extra, dict) else enumerate(_as_list(extra))
        for key, value in items:
            ref = str(value).split("=", 1)[-1]
            if ref.startswith(("docker-image://", "service:", "target:")):
                continue
            if escapes_snapshot(ref, self.compose_dir):
                self.deny(
                    PolicyRule.BUILD_CONTEXT_ESCAPE,
                    f"{field}.additional_contexts.{key}",
                    "additional build contexts must stay inside the snapshot",
                )
        if build.get("ssh"):
            self.deny(
                PolicyRule.CREDENTIAL_PROPAGATION, f"{field}.ssh", "SSH agent forwarding into builds is not allowed"
            )
        if build.get("secrets"):
            self.deny(PolicyRule.CREDENTIAL_PROPAGATION, f"{field}.secrets", "build secrets come from the host")
        network = build.get("network")
        if network is not None and str(network).lower() not in {"none", "default"}:
            self.deny(PolicyRule.BUILD_PRIVILEGE, f"{field}.network", "builds run without network unless approved")
        if build.get("privileged") or build.get("entitlements"):
            self.deny(PolicyRule.BUILD_PRIVILEGE, field, "privileged builds and entitlements are not allowed")
        args = build.get("args") or {}
        arg_values = list(args.values()) if isinstance(args, dict) else [None if "=" not in str(a) else a for a in args]
        if any(v is None or _INTERPOLATION.search(str(v)) for v in arg_values):
            self.deny(
                PolicyRule.CREDENTIAL_PROPAGATION,
                f"{field}.args",
                "build args may not be read from the host environment",
            )

    def _check_environment(self, env: Any, field: str) -> None:
        if env is None:
            return
        if isinstance(env, dict):
            for key, value in env.items():
                if value is None:
                    self.deny(
                        PolicyRule.CREDENTIAL_PROPAGATION,
                        f"{field}.{key}",
                        "pass-through variables leak the host environment",
                    )
                elif _INTERPOLATION.search(str(value)):
                    self.deny(
                        PolicyRule.CREDENTIAL_PROPAGATION,
                        f"{field}.{key}",
                        "host environment interpolation is not allowed",
                    )
            return
        for idx, item in enumerate(_as_list(env)):
            text = str(item)
            if "=" not in text:
                self.deny(
                    PolicyRule.CREDENTIAL_PROPAGATION,
                    f"{field}[{idx}]",
                    "pass-through variables leak the host environment",
                )
            elif _INTERPOLATION.search(text.split("=", 1)[1]):
                self.deny(
                    PolicyRule.CREDENTIAL_PROPAGATION,
                    f"{field}[{idx}]",
                    "host environment interpolation is not allowed",
                )

    def _fill_limits(self, svc: dict[str, Any], normalized_svc: dict[str, Any], field: str) -> None:
        deploy = svc.get("deploy") if isinstance(svc.get("deploy"), dict) else {}
        limits = ((deploy.get("resources") or {}).get("limits") or {}) if isinstance(deploy, dict) else {}
        if not isinstance(limits, dict):
            limits = {}
        missing: list[str] = []
        if svc.get("mem_limit") is None and limits.get("memory") is None:
            missing.append("memory")
            normalized_svc["mem_limit"] = _mib_to_compose(self.limits.memory_mib)
        if svc.get("cpus") is None and limits.get("cpus") is None:
            missing.append("cpus")
            normalized_svc["cpus"] = self.limits.cpu_cores
        if svc.get("pids_limit") is None and limits.get("pids") is None:
            missing.append("pids")
            normalized_svc["pids_limit"] = self.limits.pids
        if missing:
            self.warn(
                PolicyRule.MISSING_RESOURCE_LIMITS,
                field,
                "missing resource limits auto-filled from policy: " + ", ".join(missing),
            )


def _deep_copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _deep_copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep_copy(v) for v in value]
    return value


def analyze_compose(
    compose: dict[str, Any],
    *,
    compose_dir: str = ".",
    limits: ResourceLimits | None = None,
    allow_reserved_labels: bool = False,
) -> ComposePolicyReport:
    """Validate a compose document and return the decision, warnings and normalized document.

    ``compose_dir`` is the directory of the compose file relative to the snapshot root; relative
    paths inside the document are resolved against it. ``allow_reserved_labels`` is only used to
    self-check documents generated by the launcher (which owns the ``org.bugclone.*`` labels).
    """
    if not isinstance(compose, dict):
        return ComposePolicyReport(
            decision=PolicyDecision(
                allowed=False,
                violations=[_violation(PolicyRule.INVALID_COMPOSE, "$", "compose document must be a mapping")],
            )
        )
    checker = _ComposeChecker(compose, compose_dir, limits or ResourceLimits(), allow_reserved_labels)
    checker.run()
    return ComposePolicyReport(
        decision=PolicyDecision(allowed=not checker.violations, violations=checker.violations),
        warnings=checker.warnings,
        normalized=checker.normalized if not checker.violations else {},
    )


def validate_compose_policy(compose: dict[str, Any]) -> PolicyDecision:
    """FR-11 / T-05: deny dangerous compose features before anything is started."""
    return analyze_compose(compose).decision


# ------------------------------------------------------------------------------------------ manifests
_PROFILE_RANK = {RunProfile.LOCAL_TRUSTED: 0, RunProfile.HARDENED: 1, RunProfile.CLUSTER: 1}


def _egress_target_forbidden(target: str) -> bool:
    host = target.strip().lower()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0]
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    if not host or host in _FORBIDDEN_EGRESS_HOSTS or host.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified
    )


def _check_services(services: list[ServiceSpec], *, profile: RunProfile) -> list[PolicyViolation]:
    violations: list[PolicyViolation] = []
    names = [s.name for s in services]
    seen: set[str] = set()
    for name in names:
        if name in seen:
            violations.append(_violation(PolicyRule.DUPLICATE_SERVICE, f"services.{name}", "duplicate service name"))
        seen.add(name)
    for svc in services:
        field = f"services.{svc.name}"
        if not svc.image and not svc.build_context_ref:
            violations.append(
                _violation(PolicyRule.SERVICE_SOURCE_MISSING, field, "service needs an image or a build context")
            )
        if svc.image and is_floating_image(svc.image):
            violations.append(
                _violation(PolicyRule.FLOATING_TAG, f"{field}.image", "launch manifests require pinned image tags")
            )
        if svc.image and _mentions_socket(svc.image):
            violations.append(_violation(PolicyRule.DOCKER_SOCKET, f"{field}.image", "invalid image reference"))
        if svc.build_context_ref is not None:
            if escapes_snapshot(svc.build_context_ref):
                violations.append(
                    _violation(
                        PolicyRule.BUILD_CONTEXT_ESCAPE,
                        f"{field}.build_context_ref",
                        "build context must be a relative directory inside the snapshot",
                    )
                )
            if profile is RunProfile.CLUSTER:
                violations.append(
                    _violation(
                        PolicyRule.CLUSTER_BUILD_UNSUPPORTED,
                        f"{field}.build_context_ref",
                        "the cluster profile runs prebuilt pinned images only",
                    )
                )
        if svc.dockerfile is not None and escapes_snapshot(svc.dockerfile):
            violations.append(
                _violation(
                    PolicyRule.BUILD_CONTEXT_ESCAPE,
                    f"{field}.dockerfile",
                    "Dockerfile must be a relative path inside the service build context",
                )
            )
        for key, value in svc.env.items():
            if _INTERPOLATION.search(value):
                violations.append(
                    _violation(
                        PolicyRule.CREDENTIAL_PROPAGATION,
                        f"{field}.env.{key}",
                        "environment values may not interpolate host variables",
                    )
                )
        for dep in svc.depends_on:
            if dep not in seen:
                violations.append(
                    _violation(
                        PolicyRule.UNKNOWN_SERVICE, f"{field}.depends_on", "depends_on references an unknown service"
                    )
                )
        if svc.healthcheck.argv is not None and any(_mentions_socket(a) for a in svc.healthcheck.argv):
            violations.append(
                _violation(
                    PolicyRule.DOCKER_SOCKET, f"{field}.healthcheck.argv", "healthcheck references an engine socket"
                )
            )
    return violations


def _clamped_runtime(runtime: RuntimeSpec, limits: ResourceLimits) -> RuntimeSpec:
    return runtime.model_copy(
        update={
            "cpu_cores": min(runtime.cpu_cores, limits.cpu_cores),
            "memory_mib": min(runtime.memory_mib, limits.memory_mib),
            "disk_mib": min(runtime.disk_mib, limits.disk_mib),
            "pids": min(runtime.pids, limits.pids),
            "ttl_seconds": min(runtime.ttl_seconds, limits.ttl_seconds),
        }
    )


def compile_launch_manifest(
    app: AppSpec,
    *,
    project_id: str,
    run_id: str,
    policy: ProjectPolicy,
    granted: set[ApprovalType],
    now: datetime | None = None,
    fault_proxies: Sequence[FaultProfile] = (),
) -> tuple[LaunchManifest, PolicyDecision]:
    """Compile an AppSpec into a safe LaunchManifest and the policy decision.

    ``AppSpec.auth`` and ``AppSpec.shared_env`` are copied to the manifest (the launcher mints actor
    tokens and injects shared env values from it). ``fault_proxies`` are the approved FP-14 fault
    profiles the runner places in front of their target services at provision time; they are part of
    the manifest id (and so of the launch approval's scope).

    The manifest is returned even when denied (for review/preview); callers must check
    ``decision.allowed`` and runners re-validate it before provisioning.
    """
    moment = now or datetime.now(UTC)
    violations: list[PolicyViolation] = []
    profile = app.runtime.profile

    if profile not in policy.allowed_profiles:
        violations.append(
            _violation(PolicyRule.PROFILE_NOT_ALLOWED, "runtime.profile", "isolation profile is not allowed by policy")
        )
    if policy.require_hardened and profile is not RunProfile.HARDENED:
        violations.append(
            _violation(PolicyRule.HARDENED_REQUIRED, "runtime.profile", "project policy requires the hardened profile")
        )
    if (
        _PROFILE_RANK[profile] < _PROFILE_RANK[policy.default_profile]
        and ApprovalType.CHANGE_ISOLATION_PROFILE not in granted
    ):
        violations.append(
            _violation(
                PolicyRule.ISOLATION_DOWNGRADE,
                "runtime.profile",
                "weaker isolation than the project default needs CHANGE_ISOLATION_PROFILE approval",
            )
        )
    if app.runtime.allow_egress:
        if ApprovalType.ALLOW_TARGET_EXTERNAL_SANDBOX not in granted:
            violations.append(
                _violation(
                    PolicyRule.EGRESS_NOT_APPROVED,
                    "runtime.allow_egress",
                    "execution egress needs ALLOW_TARGET_EXTERNAL_SANDBOX approval",
                )
            )
        for idx, target in enumerate(app.runtime.allow_egress):
            if _egress_target_forbidden(target):
                violations.append(
                    _violation(
                        PolicyRule.EGRESS_TARGET_FORBIDDEN,
                        f"runtime.allow_egress[{idx}]",
                        "private, loopback, link-local and metadata targets are never allowed",
                    )
                )
    violations.extend(_check_services(app.services, profile=profile))
    service_names = {s.name for s in app.services}
    for attr in ("database_service", "api_service", "ui_service"):
        ref = getattr(app, attr)
        if ref is not None and ref not in service_names:
            violations.append(_violation(PolicyRule.UNKNOWN_SERVICE, attr, f"{attr} references an unknown service"))

    proxies, proxy_violations = _check_fault_proxies(app.services, fault_proxies, profile=profile)
    violations.extend(proxy_violations)
    held, held_violations = _held_services(app, proxies)
    violations.extend(held_violations)

    runtime = _clamped_runtime(app.runtime, policy.limits)
    app_spec_hash = content_hash(app)
    has_build = any(s.build_context_ref for s in app.services)
    build_egress = has_build and ApprovalType.ENABLE_DEPENDENCY_EGRESS in granted
    manifest_id = (
        "lm-"
        + content_hash(
            {
                "app_spec_hash": app_spec_hash,
                "project_id": project_id,
                "run_id": run_id,
                "policy": policy.model_dump(mode="json"),
                "granted": sorted(g.value for g in granted),
                "policy_version": POLICY_VERSION,
                **({"fault_proxies": [p.fingerprint() for p in proxies]} if proxies else {}),
            }
        ).split(":", 1)[1][:32]
    )
    expires_at = moment + timedelta(seconds=runtime.ttl_seconds)
    labels = {
        LABEL_RUN_ID: run_id,
        LABEL_PROJECT_ID: project_id,
        LABEL_MANIFEST_ID: manifest_id,
        LABEL_PROFILE: profile.value,
        LABEL_POLICY_VERSION: POLICY_VERSION,
        LABEL_TTL_SECONDS: str(runtime.ttl_seconds),
        LABEL_EXPIRES_AT: str(epoch_seconds(expires_at)),
    }
    if profile is RunProfile.HARDENED:
        labels[LABEL_OCI_RUNTIME] = HARDENED_OCI_RUNTIME
    manifest = LaunchManifest(
        manifest_id=manifest_id,
        project_id=project_id,
        run_id=run_id,
        app_spec_hash=app_spec_hash,
        snapshot_sha256=app.source.snapshot_sha256,
        services=[s.model_copy(deep=True) for s in app.services],
        runtime=runtime,
        build_egress_allowed=build_egress,
        labels=labels,
        policy_version=POLICY_VERSION,
        auth=app.auth.model_copy(deep=True) if app.auth is not None else None,
        shared_env=[k.model_copy(deep=True) for k in app.shared_env],
        fault_proxies=proxies,
        held_services=held if not held_violations else [],
    )
    return manifest, PolicyDecision(allowed=not violations, violations=violations)


def _held_services(app: AppSpec, proxies: Sequence[FaultProfile]) -> tuple[list[str], list[PolicyViolation]]:
    """FP-06: every service of a composite-dataset app that is not one of its stores is held back until the
    load barrier is released. A store may not need a held service, and a fault proxy (placed at provision
    time) may not sit in front of a held service."""
    if app.composite is None:
        return [], []
    stores = set(app.composite.store_services())
    held = [s.name for s in app.services if s.name not in stores]
    violations: list[PolicyViolation] = []
    for svc in app.services:
        if svc.name in stores and set(svc.depends_on) - stores:
            violations.append(
                _violation(
                    PolicyRule.COMPOSITE_STORE_DEPENDENCY,
                    f"services[{svc.name}].depends_on",
                    "a composite store starts before the barrier and cannot depend on a held service",
                )
            )
    for idx, proxy in enumerate(proxies):
        if proxy.target_service in held:
            violations.append(
                _violation(
                    PolicyRule.FAULT_PROXY_INVALID,
                    f"fault_proxies[{idx}]",
                    "a fault proxy cannot target a service held back for the composite barrier",
                )
            )
    return held, violations


def fault_proxy_port(services: Sequence[ServiceSpec], profile: FaultProfile) -> int | None:
    """The service port a fault proxy forwards to: the profile's ``port`` or the service's ``internal_port``."""
    if profile.port is not None:
        return int(profile.port)
    for svc in services:
        if svc.name == profile.target_service and svc.internal_port is not None:
            return int(svc.internal_port)
    return None


def _check_fault_proxies(
    services: Sequence[ServiceSpec], fault_proxies: Sequence[FaultProfile], *, profile: RunProfile
) -> tuple[list[FaultProfile], list[PolicyViolation]]:
    """Approved FP-14 proxies that can be placed: one per known service with a port, never on the
    cluster profile (the Kubernetes runner has no fault hook). Invalid entries are reported, not kept."""
    kept: list[FaultProfile] = []
    violations: list[PolicyViolation] = []
    names = {s.name for s in services}
    seen: set[str] = set()
    for index, proxy in enumerate(fault_proxies):
        field = f"fault_proxies[{index}]"
        if profile is RunProfile.CLUSTER:
            violations.append(
                _violation(PolicyRule.FAULT_PROXY_INVALID, field, "the cluster profile cannot place fault proxies")
            )
            continue
        if proxy.target_service not in names:
            violations.append(
                _violation(
                    PolicyRule.UNKNOWN_SERVICE, f"{field}.target_service", "fault proxy targets an unknown service"
                )
            )
            continue
        if proxy.target_service in seen:
            violations.append(
                _violation(PolicyRule.FAULT_PROXY_INVALID, field, "at most one fault proxy per target service")
            )
            continue
        if fault_proxy_port(services, proxy) is None:
            violations.append(
                _violation(
                    PolicyRule.FAULT_PROXY_INVALID,
                    f"{field}.port",
                    "the target service has no internal_port; the fault profile must name the port",
                )
            )
            continue
        seen.add(proxy.target_service)
        kept.append(proxy.model_copy(deep=True))
    return kept, violations


def validate_launch_manifest(manifest: LaunchManifest) -> PolicyDecision:
    """Re-validate a manifest before provisioning (the manifest may have been stored and reloaded)."""
    violations = _check_services(manifest.services, profile=manifest.runtime.profile)
    if manifest.runtime.network != "isolated":
        violations.append(_violation(PolicyRule.NETWORK_NOT_ISOLATED, "runtime.network", "network must be isolated"))
    for idx, target in enumerate(manifest.runtime.allow_egress):
        if _egress_target_forbidden(target):
            violations.append(
                _violation(
                    PolicyRule.EGRESS_TARGET_FORBIDDEN,
                    f"runtime.allow_egress[{idx}]",
                    "private, loopback, link-local and metadata targets are never allowed",
                )
            )
    _, proxy_violations = _check_fault_proxies(
        manifest.services, manifest.fault_proxies, profile=manifest.runtime.profile
    )
    violations.extend(proxy_violations)
    for key in (LABEL_RUN_ID, LABEL_PROJECT_ID):
        if manifest.labels.get(key) is None:
            violations.append(_violation(PolicyRule.RESERVED_LABEL_MISSING, f"labels.{key}", "ownership label missing"))
    if manifest.labels.get(LABEL_RUN_ID) not in (None, manifest.run_id) or manifest.labels.get(
        LABEL_PROJECT_ID
    ) not in (None, manifest.project_id):
        violations.append(_violation(PolicyRule.LABEL_SPOOFING, "labels", "ownership labels do not match the manifest"))
    unknown = [k for k in manifest.labels if not k.startswith(LABEL_PREFIX)]
    if unknown:
        violations.append(_violation(PolicyRule.LABEL_SPOOFING, "labels", "only org.bugclone.* labels are allowed"))
    return PolicyDecision(allowed=not violations, violations=violations)
