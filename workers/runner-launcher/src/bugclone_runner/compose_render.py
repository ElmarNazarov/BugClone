# SPDX-License-Identifier: Apache-2.0
"""Generate the sandbox compose document from an approved LaunchManifest (guide §6 sandbox rules).

The generated file is the launcher's own artifact: an internal (default-deny egress) network
``bc-<runtime8>-net``, ownership labels on every resource, no published ports, no host paths,
per-service resource limits, ``no-new-privileges`` and the ``runsc`` runtime for the hardened
profile. Injected env values live in per-service env files inside the sandbox directory.
"""

from __future__ import annotations

import ipaddress
import itertools
import secrets
from collections.abc import Iterable, Mapping, Sequence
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
#: First host offset of the static service addresses on a hardened sandbox subnet (.1 is the bridge).
STATIC_HOST_OFFSET = 10
#: Default pool of the hardened profile's per-sandbox /24 subnets (BUGCLONE_HARDENED_SUBNET_POOL).
DEFAULT_HARDENED_SUBNET_POOL = "10.213.0.0/16"


def static_addresses(subnet: str, services: Sequence[str]) -> dict[str, str]:
    """Deterministic IPv4 address per service on a sandbox subnet (in service order).

    The hardened profile cannot use Docker's embedded resolver (127.0.0.11): runsc's network stack
    does not see the iptables redirect behind it, so names are resolved through /etc/hosts instead."""
    net = ipaddress.ip_network(subnet)
    if not isinstance(net, ipaddress.IPv4Network):
        raise ValueError("the hardened sandbox subnet must be IPv4")
    hosts = list(itertools.islice(net.hosts(), STATIC_HOST_OFFSET, STATIC_HOST_OFFSET + len(services)))
    if len(hosts) < len(services):
        raise ValueError(f"subnet {subnet} is too small for {len(services)} services")
    return {name: str(addr) for name, addr in zip(services, hosts, strict=True)}


def hardened_subnet_candidates(pool: str, *, count: int = 8) -> list[str]:
    """Distinct random /24 subnets of ``pool``; the launcher tries them until Docker accepts one that
    does not overlap an existing network."""
    net = ipaddress.ip_network(pool)
    if not isinstance(net, ipaddress.IPv4Network) or net.prefixlen > 23:
        raise ValueError("the hardened subnet pool must be an IPv4 network of /23 or larger")
    total = 2 ** (24 - net.prefixlen)
    picks: list[str] = []
    seen: set[int] = set()
    while len(picks) < min(count, total):
        index = secrets.randbelow(total)
        if index in seen:
            continue
        seen.add(index)
        picks.append(str(ipaddress.ip_network((int(net.network_address) + index * 256, 24))))
    return picks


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
    subnet: str | None = None,
) -> dict[str, Any]:
    """Compose document for one sandbox. ``env_files`` maps service -> env file path relative to the
    compose file directory; ``built_images`` maps service -> locally built image tag. With ``subnet``
    (the hardened profile) every service gets a static address on that subnet and resolves the other
    services through ``extra_hosts`` instead of Docker's embedded DNS."""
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
    network: dict[str, Any] = {
        "name": network_name(runtime_id),
        "driver": "bridge",
        "internal": True,
        "labels": dict(labels),
    }
    if subnet is not None:
        addresses = static_addresses(subnet, [svc.name for svc in manifest.services])
        hostnames = {name: services[name]["hostname"] for name in addresses}
        entries = [f"{name}:{addr}" for name, addr in addresses.items()]
        entries += [f"{hostnames[name]}:{addr}" for name, addr in addresses.items()]
        network["ipam"] = {"config": [{"subnet": subnet}]}
        for name, addr in addresses.items():
            services[name]["networks"] = {NETWORK_KEY: {"ipv4_address": addr}}
            services[name]["extra_hosts"] = list(entries)
    doc: dict[str, Any] = {
        "name": project_name(runtime_id),
        "services": services,
        "networks": {NETWORK_KEY: network},
    }
    if volumes:
        doc["volumes"] = volumes
    return doc
