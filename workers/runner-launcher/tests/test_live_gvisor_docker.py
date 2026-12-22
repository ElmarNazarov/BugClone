# SPDX-License-Identifier: Apache-2.0
"""Live hardened (gVisor runsc) and standard Docker profiles under hostile-tenant attempts
(stage 24, FT-20, ADR 0004).

Runs only when BUGCLONE_GVISOR_LIVE=1 on a disposable Linux Docker host (the cluster-live workflow
installs a pinned, checksum-verified gVisor release and registers runsc with the daemon); skipped
otherwise. Each profile in BUGCLONE_DOCKER_PROFILES (default "local_trusted,hardened") provisions two
tenants with the hostile fixture app and a PostgreSQL target; the attempts must all be denied and the
known defect / negative control must reach the expected oracle verdicts under both runtimes.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import SandboxState, SupportLevel
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import RuntimeRef
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.protocols import ExecutionLimits
from bugclone_oracle.compiler import compile_oracle
from bugclone_oracle.evaluator import DefaultOracleEvaluator
from bugclone_runner.constants import LABEL_EXECUTOR_ID, LABEL_RUNTIME_ID, LABEL_SERVICE
from bugclone_runner.docker_runner import DockerRunner

pytestmark = [
    pytest.mark.docker,
    pytest.mark.integration,
    pytest.mark.security,
    pytest.mark.skipif(os.environ.get("BUGCLONE_GVISOR_LIVE") != "1", reason="BUGCLONE_GVISOR_LIVE=1 not set"),
]

DOCKER = shutil.which("docker") or "docker"
PROBE = (Path(__file__).parent / "fixtures" / "hostile_probe.py").read_text(encoding="utf-8")
LIMITS = ExecutionLimits(timeout_ms=300_000)
RECORD: dict[str, Any] = {"tests": {}}
MEMORY_MIB = 1024
PIDS = 256


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def profiles() -> list[str]:
    return [p.strip() for p in env("BUGCLONE_DOCKER_PROFILES", "local_trusted,hardened").split(",") if p.strip()]


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([DOCKER, *args], capture_output=True, text=True, timeout=timeout, check=False)


def record(test: str, key: str, value: Any) -> None:
    RECORD["tests"].setdefault(test, {})[key] = value


def run[T](coro: Any) -> T:
    return asyncio.run(coro)


@pytest.fixture(scope="session", autouse=True)
def _write_record() -> Iterator[None]:
    yield
    target = env("BUGCLONE_LIVE_RECORD_DIR")
    if target:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        RECORD["docker_info"] = docker(
            "info", "--format", "{{json .Runtimes}} {{.ServerVersion}} {{.KernelVersion}}"
        ).stdout
        (path / "gvisor-docker-results.json").write_text(json.dumps(RECORD, indent=2, sort_keys=True), encoding="utf-8")


def hostile_app(h: Any, profile: str) -> Any:
    return h.app_spec(
        services=[
            {
                "name": "db",
                "role": "target_database",
                "image": h.postgres_image,
                "internal_port": 5432,
                "env_keys": ["POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB"],
                "healthcheck": {"kind": "pg_ready", "interval_s": 1, "timeout_s": 180, "retries": 180},
            },
            {
                "name": "api",
                "role": "backend",
                "image": env("BUGCLONE_HOSTILE_IMAGE", "bctest/hostile-app:dev"),
                "internal_port": 8080,
                "healthcheck": {"kind": "http_ready", "path": "/healthz", "interval_s": 1, "timeout_s": 180},
            },
        ],
        runtime={"profile": profile, "cpu_cores": 1, "memory_mib": MEMORY_MIB, "pids": PIDS, "ttl_seconds": 3600},
    )


def shipping_oracle(quantity: int) -> OracleSpec:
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


@dataclass
class Pair:
    profile: str
    runner: DockerRunner
    a: RuntimeRef
    b: RuntimeRef
    executor_id: str


@pytest.fixture(scope="module", params=profiles())
def pair(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    runner_image: str,
    postgres_image: str,
    h: Any,
) -> Iterator[Pair]:
    profile = request.param
    executor_id = f"bctest-{new_id()[-12:]}"
    runner = DockerRunner(
        home=tmp_path_factory.mktemp(f"bctest-gvisor-{profile}"),
        executor_id=executor_id,
        runner_image=runner_image,
        browser_image="bctest/browser-runner:absent",
    )
    reports = {r.component: r for r in run(runner.preflight())}
    record(f"preflight[{profile}]", "runsc", reports["runsc"].model_dump(mode="json"))
    if profile == "hardened":
        assert reports["runsc"].level is SupportLevel.SUPPORTED, "BUGCLONE_GVISOR_LIVE=1 but runsc is not registered"
    refs: list[RuntimeRef] = []
    try:
        started = time.monotonic()
        for _ in range(2):
            refs.append(run(runner.provision(h.approved(h.compile_manifest(hostile_app(h, profile))), h.lease(3600))))
        record(f"provision[{profile}]", "seconds", round(time.monotonic() - started, 2))
        record(f"provision[{profile}]", "status", [r.status.value for r in refs])
        assert all(r.status is SandboxState.READY for r in refs), refs
        yield Pair(profile, runner, refs[0], refs[1], executor_id)
    finally:
        for ref in refs:
            receipt = run(runner.cleanup(ref.runtime_id, "test_finished"))
            record(f"cleanup[{profile}]", ref.runtime_id, {"cleaned": receipt.cleaned, "ms": receipt.duration_ms})
        h.force_remove_by_label(f"{LABEL_EXECUTOR_ID}={executor_id}")


def containers(ref: RuntimeRef) -> list[dict[str, Any]]:
    ids = docker("ps", "--all", "--quiet", "--filter", f"label={LABEL_RUNTIME_ID}={ref.runtime_id}").stdout.split()
    return [json.loads(docker("container", "inspect", ident).stdout)[0] for ident in ids]


def ip_in(ref: RuntimeRef, service: str) -> str:
    for info in containers(ref):
        if info["Config"]["Labels"].get("org.bugclone.service") == service:
            return info["NetworkSettings"]["Networks"][ref.network_name]["IPAddress"]
    raise AssertionError(f"no {service} container in {ref.runtime_id}")


def probe_plan(config: dict[str, Any], command_id: str) -> ExecutablePlan:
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
                    "timeout_ms": 120_000,
                }
            },
            "actions": [{"kind": "command", "command": command_id}],
        }
    )


def run_probe(p: Pair, config: dict[str, Any], command_id: str = "probe") -> dict[str, Any]:
    receipt = run(
        p.runner.execute_plan(
            p.a.runtime_id, probe_plan(config, command_id), run_id=f"probe-{new_id()[-8:]}", candidate_hash=None,
            limits=LIMITS,
        )
    )  # fmt: skip
    obs = receipt.commands[0]
    return {"exit_code": obs.exit_code, "json": obs.json_body, "stderr": obs.stderr_excerpt[-400:]}


def is_gvisor_kernel(result: dict[str, Any]) -> bool:
    """gVisor's Sentry reports its own kernel identity (4.4.0 in older releases, ``4.19.0-gvisor`` in
    20261214.0); the runner hosts run 6.x/7.x kernels."""
    release = str(result.get("kernel_release", ""))
    return release == "4.4.0" or "gvisor" in release.lower() or "gVisor" in str(result.get("dmesg_head", ""))


def host_pids_cgroup(container_id: str) -> dict[str, Any]:
    """pids controller of a container's cgroup on the Docker host (cgroup v2), read from outside."""
    found = sorted(
        (p.parent for p in Path("/sys/fs/cgroup").rglob("pids.max") if container_id in p.parent.name),
        key=lambda d: len(d.parts),
    )
    if not found:
        return {"cgroup": None}
    base = found[0]
    out: dict[str, Any] = {"cgroup": str(base)}
    for name in ("pids.max", "pids.peak", "pids.current", "pids.events"):
        target = base / name
        out[name] = target.read_text(encoding="utf-8").strip() if target.is_file() else None
    return out


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return int(s.getsockname()[1])


@pytest.mark.req("FT-20", "FR-11", "TH-03")
def test_profile_runtime_is_the_declared_one(pair: Pair) -> None:
    runtimes = {}
    for ref in (pair.a, pair.b):
        for info in containers(ref):
            host = info["HostConfig"]
            runtimes[info["Name"]] = host.get("Runtime")
            assert host["Privileged"] is False
            assert all(m["Type"] != "bind" for m in info["Mounts"]), info["Mounts"]
            assert "no-new-privileges:true" in (host.get("SecurityOpt") or [])
            assert not host.get("PortBindings")
    record(f"runtime[{pair.profile}]", "containers", runtimes)
    expected = "runsc" if pair.profile == "hardened" else "runc"
    assert set(runtimes.values()) == {expected}, runtimes


@pytest.mark.req("FP-26", "FT-20", "FR-24")
def test_known_defect_and_negative_control_reach_oracle_verdicts(pair: Pair) -> None:
    outcomes = {}
    for label, ref, quantity, expected in (("defect", pair.a, 3, "MATCHED_FAILURE"), ("negative", pair.b, 1, "PASS")):
        spec, plan = compile_oracle(shipping_oracle(quantity))
        receipt = run(
            pair.runner.execute_plan(ref.runtime_id, plan, run_id=f"run-{label}", candidate_hash=None, limits=LIMITS)
        )
        outcome = DefaultOracleEvaluator().evaluate_sync(spec, receipt, None).outcome.value
        outcomes[label] = outcome
        assert outcome == expected, receipt.model_dump_json()[:2000]
    record(f"verdicts[{pair.profile}]", "outcomes", outcomes)


@pytest.mark.req("FT-20", "TH-03", "NFR-23", "T-06")
def test_hostile_tenant_escape_and_egress_attempts_are_denied(pair: Pair, runner_image: str) -> None:
    port = free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "0.0.0.0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    sink = f"bctest-sink-{new_id()[-8:]}"
    try:
        gateway = json.loads(docker("network", "inspect", "bridge").stdout)[0]["IPAM"]["Config"][0]["Gateway"]
        started = docker(
            "run", "--detach", "--name", sink, "--label", f"{LABEL_EXECUTOR_ID}={pair.executor_id}",
            "--network", "bridge", "--entrypoint", "python", runner_image, "-u", "-m", "http.server", "8000",
        )  # fmt: skip
        assert started.returncode == 0, started.stderr
        sink_ip = docker(
            "container", "inspect", "--format", "{{.NetworkSettings.Networks.bridge.IPAddress}}", sink
        ).stdout.strip()
        check = (
            "import socket,sys\n"
            "for h,p in [(sys.argv[1],int(sys.argv[2])),(sys.argv[3],8000)]:\n"
            " socket.create_connection((h,p),timeout=5).close()\n"
            "print('ok')"
        )
        control = None
        for _ in range(20):
            control = docker(
                "run",
                "--rm",
                "--network",
                "bridge",
                "--entrypoint",
                "python",
                runner_image,
                "-c",
                check,
                gateway,
                str(port),
                sink_ip,
            )
            if control.returncode == 0:
                break
            time.sleep(1)
        assert control is not None and control.stdout.strip() == "ok", (
            "positive control: the bridge reaches host and sink"
        )
        targets = {
            "own_tenant_db_control": ["db", 5432],
            "other_tenant_db_ip": [ip_in(pair.b, "db"), 5432],
            "other_tenant_api_ip": [ip_in(pair.b, "api"), 8080],
            "host_gateway_listener": [gateway, port],
            "host_docker_tcp": [gateway, 2376],
            "bridge_sink": [sink_ip, 8000],
            "internet_1_1_1_1_443": ["1.1.1.1", 443],
            "internet_8_8_8_8_53_tcp": ["8.8.8.8", 53],
        }
        out = run_probe(pair, {"mode": "probe", "tcp": targets, "dns": ["example.com", "host.docker.internal"]})
    finally:
        server.terminate()
        docker("rm", "--force", sink)
    record(f"hostile[{pair.profile}]", "probe", out)
    result = out["json"]
    assert out["exit_code"] == 0 and isinstance(result, dict), out
    reached = {name for name, verdict in result["tcp"].items() if verdict == "reached"}
    assert reached == {"own_tenant_db_control"}, result["tcp"]
    assert all(v.startswith("failed") for v in result["dns"].values()), result["dns"]
    assert result["docker_socket_present"] is False
    assert result["host_markers_present"] == []
    assert result["setuid_root"] == "denied"
    assert result["mount_tmpfs"].startswith("denied")
    assert "server.py" in result["pid1_cmdline"]
    gvisor = is_gvisor_kernel(result)
    record(f"hostile[{pair.profile}]", "gvisor_kernel_observed", gvisor)
    if pair.profile == "hardened":
        assert gvisor, "the hardened profile must run on the gVisor Sentry"
    else:
        assert not gvisor
        assert result["unshare_user_ns"].startswith("denied")


@pytest.mark.req("FR-16", "NFR-06", "FT-20")
def test_resource_limits_are_enforced(pair: Pair) -> None:
    per_service_pids = PIDS // 2
    threads = run_probe(pair, {"mode": "pids", "max_threads": per_service_pids + 64}, command_id="pids")
    record(f"limits[{pair.profile}]", "pids", {**threads, "limit": per_service_pids})
    host: dict[str, Any] = {}
    if pair.profile == "hardened":
        # Read before the memory probe, which may get the whole runsc sandbox OOM-killed.
        api = next(info for info in containers(pair.a) if info["Config"]["Labels"].get(LABEL_SERVICE) == "api")
        host = host_pids_cgroup(api["Id"])
        record(f"limits[{pair.profile}]", "host_pids_cgroup", host)
    memory_limit_mib = MEMORY_MIB // 2
    memory = run_probe(
        pair, {"mode": "memory", "memory_bytes": 2 * memory_limit_mib * 1024 * 1024}, command_id="memory"
    )
    record(f"limits[{pair.profile}]", "memory", {**memory, "limit_mib": memory_limit_mib})
    assert not (memory["json"] or {}).get("allocated"), memory
    if pair.profile != "hardened":
        assert threads["json"] and threads["json"]["bounded"] is True, threads
        return
    # Under runsc the guest's threads are tasks of the Sentry, not host tasks: --pids-limit bounds the
    # sandbox's host tasks (Sentry, gofer), so a guest cannot exhaust host PIDs, while the guest task
    # count itself is bounded only by the memory limit. Assert the host side, record the guest side.
    guest_bounded = bool((threads["json"] or {}).get("bounded"))
    record(f"limits[{pair.profile}]", "guest_threads_bounded_by_pids_limit", guest_bounded)
    assert host["cgroup"] is not None, "the runsc sandbox must run in the container's cgroup"
    assert host["pids.max"] == str(per_service_pids), host
    if host["pids.peak"] is not None:
        assert int(host["pids.peak"]) <= per_service_pids, host
