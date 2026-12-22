# SPDX-License-Identifier: Apache-2.0
"""Hardened (gVisor) profile without Docker's embedded DNS (stage 24, found by the cluster-live run).

runsc's network stack does not see the iptables redirect behind Docker's embedded resolver
(127.0.0.11), so service names did not resolve and every hardened sandbox came up UNHEALTHY
(health error "dns"). The hardened profile therefore gives each service a static address on its own
internal subnet and resolves every service name through /etc/hosts (compose extra_hosts for the
targets, --add-host for executor, probe and browser containers).
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import SandboxState
from bugclone_domain.errors import UnsupportedError
from bugclone_runner.compose_render import hardened_subnet_candidates, render_compose, static_addresses
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import built_image_tag, network_name, project_name
from bugclone_runner.policy import analyze_compose
from bugclone_runner.sandbox_state import SandboxRecord, write_record

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"
EXPIRES = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
SUBNET = "10.213.7.0/24"


def _manifest(h: Any, profile: str = "hardened") -> Any:
    return h.compile_manifest(h.app_spec(runtime={"profile": profile, "cpu_cores": 2, "memory_mib": 1024}))


def _render(h: Any, manifest: Any, subnet: str | None) -> dict[str, Any]:
    return render_compose(
        manifest,
        runtime_id=RUNTIME_ID,
        executor_id="exec-1",
        expires_at=EXPIRES,
        built_images={"api": built_image_tag(RUNTIME_ID, "api")},
        env_files={},
        subnet=subnet,
    )


@pytest.mark.req("FR-11", "FT-20", "TH-03")
def test_hardened_compose_resolves_services_without_embedded_dns(h: Any) -> None:
    doc = _render(h, _manifest(h), SUBNET)
    report = analyze_compose(doc, allow_reserved_labels=True)
    assert report.decision.allowed, report.decision.violations
    net = doc["networks"]["sandbox"]
    assert net["internal"] is True and net["name"] == network_name(RUNTIME_ID)
    assert net["ipam"] == {"config": [{"subnet": SUBNET}]}
    addresses = {name: svc["networks"]["sandbox"]["ipv4_address"] for name, svc in doc["services"].items()}
    assert addresses == {"db": "10.213.7.11", "api": "10.213.7.12"}
    for name, svc in doc["services"].items():
        hosts = set(svc["extra_hosts"])
        assert {"db:10.213.7.11", "api:10.213.7.12"} <= hosts, name
        assert not any("host-gateway" in entry or "host.docker.internal" in entry for entry in hosts)
        assert svc["runtime"] == "runsc"


@pytest.mark.req("FR-11", "FR-12")
def test_without_a_subnet_the_compose_document_is_unchanged(h: Any) -> None:
    doc = _render(h, _manifest(h, "local_trusted"), None)
    assert "ipam" not in doc["networks"]["sandbox"]
    for svc in doc["services"].values():
        assert svc["networks"] == ["sandbox"]
        assert "extra_hosts" not in svc


@pytest.mark.req("FR-11")
def test_static_addresses_and_subnet_candidates() -> None:
    assert static_addresses(SUBNET, ["a", "b"]) == {"a": "10.213.7.11", "b": "10.213.7.12"}
    with pytest.raises(ValueError):
        static_addresses("10.213.7.0/28", [f"s{i}" for i in range(8)])
    with pytest.raises(ValueError):
        static_addresses("fd00::/64", ["a"])
    pool = ipaddress.ip_network("10.213.0.0/16")
    candidates = hardened_subnet_candidates("10.213.0.0/16", count=8)
    assert len(candidates) == len(set(candidates)) == 8
    for candidate in candidates:
        net = ipaddress.ip_network(candidate)
        assert net.prefixlen == 24 and net.subnet_of(pool)
    with pytest.raises(ValueError):
        hardened_subnet_candidates("10.213.0.0/25", count=1)


def _runner_with_record(tmp_path: Path, h: Any, static_hosts: dict[str, str]) -> DockerRunner:
    runner = DockerRunner(home=tmp_path / "home", docker=DockerCLI("docker-test-double"), executor_id="exec-1")
    manifest = _manifest(h)
    now = datetime.now(UTC)
    record = SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="exec-1",
        manifest=manifest,
        status=SandboxState.READY,
        created_at=now,
        expires_at=now + timedelta(seconds=600),
        project_name=project_name(RUNTIME_ID),
        network_name=network_name(RUNTIME_ID),
        subnet=SUBNET if static_hosts else None,
        static_hosts=static_hosts,
    )
    write_record(runner.home, record)
    return runner


@pytest.mark.req("FR-11", "FT-20")
def test_executor_probe_and_browser_containers_get_the_static_hosts(tmp_path: Path, h: Any) -> None:
    runner = _runner_with_record(tmp_path, h, {"db": "10.213.7.11", "api": "10.213.7.12"})
    args = runner._executor_hardening(runner._record(RUNTIME_ID))
    assert args[args.index("--network") + 1] == network_name(RUNTIME_ID)
    assert args[args.index("--runtime") + 1] == "runsc"
    hosts = [args[i + 1] for i, a in enumerate(args) if a == "--add-host"]
    assert hosts == ["api:10.213.7.12", "db:10.213.7.11"]
    plain = _runner_with_record(tmp_path / "plain", h, {})
    assert "--add-host" not in plain._executor_hardening(plain._record(RUNTIME_ID))


@pytest.mark.req("FP-14", "FR-11")
async def test_fault_proxy_is_refused_where_names_are_static(tmp_path: Path, h: Any) -> None:
    """A proxy takes over a service name through a network alias, which /etc/hosts entries bypass:
    it would silently never see traffic, so the hardened profile refuses it with a typed error."""
    runner = _runner_with_record(tmp_path, h, {"db": "10.213.7.11", "api": "10.213.7.12"})
    with pytest.raises(UnsupportedError) as info:
        await runner.attach_fault_proxy(RUNTIME_ID, {"target_service": "api"})
    assert "hardened" in info.value.message
