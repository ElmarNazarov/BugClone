# SPDX-License-Identifier: Apache-2.0
"""Generate the sandbox compose document from an approved LaunchManifest (guide §6 sandbox rules).

The generated file is the launcher's own artifact: an internal (default-deny egress) network
``bc-<runtime8>-net``, ownership labels on every resource, no published ports, no host paths,
per-service resource limits, ``no-new-privileges`` and the ``runsc`` runtime for the hardened
profile. Injected env values live in per-service env files inside the sandbox directory.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from bugclone_domain.enums import RunProfile
from bugclone_domain.models.app import LaunchManifest, ServiceSpec
from bugclone_runner.constants import (
    HARDENED_OCI_RUNTIME,
    LABEL_EXECUTOR_ID,
    LABEL_EXPIRES_AT,
    LABEL_LEASE_ID,
    LABEL_MANAGED,
    LABEL_MANAGED_VALUE,
    LABEL_ROLE,
    LABEL_RUNTIME_ID,
    LABEL_SERVICE,
    ROLE_TARGET,
)
from bugclone_runner.naming import epoch_seconds, network_name, project_name

NETWORK_KEY = "sandbox"
# Capabilities no target service needs at runtime; dropping NET_RAW also prevents ARP/raw spoofing.
TARGET_CAP_DROP = ["NET_RAW", "MKNOD", "AUDIT_WRITE", "SETFCAP"]
MIN_SERVICE_MEMORY_MIB = 64
MIN_SERVICE_PIDS = 32


def runtime_labels(
    manifest: LaunchManifest,
    *,
    runtime_id: str,
    executor_id: str,
    expires_at: datetime,
    lease_id: str | None,
) -> dict[str, str]:
    labels = dict(manifest.labels)
    labels[LABEL_MANAGED] = LABEL_MANAGED_VALUE
    labels[LABEL_RUNTIME_ID] = runtime_id
    labels[LABEL_EXECUTOR_ID] = executor_id
    labels[LABEL_EXPIRES_AT] = str(epoch_seconds(expires_at))
    if lease_id:
        labels[LABEL_LEASE_ID] = lease_id
    return labels


def per_service_limits(manifest: LaunchManifest) -> dict[str, Any]:
    """Split the sandbox budget evenly between services (Compose has no per-project cgroup)."""
    n = max(1, len(manifest.services))
    rt = manifest.runtime
    return {
        "cpus": round(max(0.1, rt.cpu_cores / n), 2),
        "memory_mib": max(MIN_SERVICE_MEMORY_MIB, rt.memory_mib // n),
        "pids": max(MIN_SERVICE_PIDS, rt.pids // n),
    }


def container_hostname(service: str, taken: Iterable[str] = ()) -> str:
    """Deterministic hostname of a target container, distinct from every service DNS name.

    The engine's embedded DNS also answers for container hostnames, so a hostname equal to the
    service name would keep resolving to the target after an FP-14 fault proxy took the name over."""
    names = set(taken) | {service}
    host = f"{service}-host"
    while host in names:
        host += "-host"
    return host


def _service(
    svc: ServiceSpec,
    *,
    image: str,
    hostname: str,
    built: bool,
    labels: Mapping[str, str],
    limits: Mapping[str, Any],
    env_file: str | None,
    hardened: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "image": image,
        "pull_policy": "never" if built else "missing",
        "hostname": hostname,
        "networks": [NETWORK_KEY],
        "labels": {**labels, LABEL_SERVICE: svc.name, LABEL_ROLE: ROLE_TARGET},
        "cpus": limits["cpus"],
        "mem_limit": f"{limits['memory_mib']}m",
        "memswap_limit": f"{limits['memory_mib']}m",
        "pids_limit": limits["pids"],
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": list(TARGET_CAP_DROP),
        "restart": "no",
        "stop_grace_period": "5s",
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "2"}},
    }
    if svc.command:
        out["command"] = list(svc.command)
    if svc.env:
        out["environment"] = dict(svc.env)
    if env_file is not None:
        out["env_file"] = [{"path": env_file, "format": "raw", "required": True}]
    if svc.internal_port:
        out["expose"] = [str(svc.internal_port)]
    if svc.depends_on:
        out["depends_on"] = list(svc.depends_on)
    mounts: list[dict[str, Any]] = []
    for vol in svc.volumes:
        if vol.kind == "tmpfs":
            mounts.append({"type": "tmpfs", "target": vol.mount_path})
        else:
            mounts.append({"type": "volume", "source": vol.name, "target": vol.mount_path})
    if mounts:
        out["volumes"] = mounts
    if hardened:
        out["runtime"] = HARDENED_OCI_RUNTIME
    return out


def render_compose(
    manifest: LaunchManifest,
    *,
    runtime_id: str,
    executor_id: str,
    expires_at: datetime,
    built_images: Mapping[str, str],
    env_files: Mapping[str, str],
    lease_id: str | None = None,
) -> dict[str, Any]:
    """Compose document for one sandbox. ``env_files`` maps service -> env file path relative to the
    compose file directory; ``built_images`` maps service -> locally built image tag."""
    labels = runtime_labels(
        manifest, runtime_id=runtime_id, executor_id=executor_id, expires_at=expires_at, lease_id=lease_id
    )
    hardened = manifest.runtime.profile is RunProfile.HARDENED
    limits = per_service_limits(manifest)
    services: dict[str, Any] = {}
    volumes: dict[str, Any] = {}
    for svc in manifest.services:
        image = built_images.get(svc.name) or svc.image
        if image is None:
            raise ValueError(f"service {svc.name!r} has neither an image nor a built image")
        services[svc.name] = _service(
            svc,
            image=image,
            hostname=container_hostname(svc.name, (other.name for other in manifest.services)),
            built=svc.name in built_images,
            labels=labels,
            limits=limits,
            env_file=env_files.get(svc.name),
            hardened=hardened,
        )
        for vol in svc.volumes:
            if vol.kind == "ephemeral":
                volumes[vol.name] = {"labels": dict(labels)}
    doc: dict[str, Any] = {
        "name": project_name(runtime_id),
        "services": services,
        "networks": {
            NETWORK_KEY: {
                "name": network_name(runtime_id),
                "driver": "bridge",
                "internal": True,
                "labels": dict(labels),
            }
        },
    }
    if volumes:
        doc["volumes"] = volumes
    return doc
