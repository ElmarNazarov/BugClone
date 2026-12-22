# SPDX-License-Identifier: Apache-2.0
"""FP-14 fault proxies in Docker sandboxes (``DockerRunner.attach_fault_proxy``).

Placement keeps callers unchanged: the target service's container leaves the sandbox network and
rejoins it under a private alias (``bc-origin-<service>``), and a hardened ``bugclone/fault-proxy``
container joins the network under the service's own name, listening on the service port and forwarding
to the private alias. Every caller that resolves ``<service>:<port>`` (other services, executors,
browsers) now goes through the proxy. Detaching removes the proxy and restores the target's aliases.
Target containers carry a hostname distinct from the service name (``compose_render.container_hostname``)
because the engine's DNS also answers for hostnames. The engine normally gives the reconnected target
its previous address back, so open connections survive; ``FaultProxyState.readdressed`` records when
it did not (connections opened before placement then break and clients must reconnect).

The proxy runs the stdlib-only program of ``bugclone_dependencies.sandbox_proxy`` with the approved
profile compiled into ``bugclone.fault-profile.v1``; it is non-root, read-only, capability-free,
resource-limited, labelled like every sandbox resource and removed by ``cleanup`` with the sandbox. Its
control channel is a Unix socket on its private tmpfs, reached with ``docker exec`` only.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from bugclone_domain.errors import (
    BackendUnavailableError,
    ConflictError,
    UnsupportedError,
    ValidationFailedError,
)
from bugclone_domain.models.faults import FaultEvent, FaultEventLog, FaultProfile
from bugclone_runner.constants import (
    CONTAINER_TMP,
    EXECUTOR_UID,
    FAULT_PROXY_PROGRAM,
    LABEL_SERVICE,
    ROLE_FAULT_PROXY,
)
from bugclone_runner.policy import fault_proxy_port
from bugclone_runner.sandbox_state import FaultProxyState, write_record

if TYPE_CHECKING:
    from bugclone_runner.docker_runner import DockerRunner
    from bugclone_runner.sandbox_state import SandboxRecord

READY_TIMEOUT_S = 30.0
MAX_EVENT_OUTPUT = 64 * 1024 * 1024
PROXY_MEMORY = "128m"
PROXY_CPUS = "0.5"
PROXY_PIDS = "64"


def origin_alias(service: str) -> str:
    return f"bc-origin-{service}"


def declared_profile(profile: Any) -> FaultProfile:
    if isinstance(profile, FaultProfile):
        return profile
    try:
        return FaultProfile.model_validate(profile)
    except Exception as exc:
        raise ValidationFailedError("invalid fault profile", details={"error": type(exc).__name__}) from None


def compile_runtime_profile(profile: FaultProfile) -> dict[str, Any]:
    """The proxy's ``bugclone.fault-profile.v1`` runtime document (compiled by ``bugclone_dependencies``)."""
    try:
        from bugclone_dependencies.faults import compile_fault_profile
    except ImportError:  # pragma: no cover - the workspace installs it on the launcher host
        raise UnsupportedError(
            "compiling fault profiles needs bugclone-dependencies on the launcher host",
            details={"remediation": "install the bugclone-dependencies workspace package next to bugclone-runner"},
        ) from None
    document: dict[str, Any] = compile_fault_profile(profile).model_dump(mode="json")
    return document


class FaultProxyHandle:
    """A placed fault proxy: attempt markers, its FaultEvents and detaching."""

    def __init__(self, runner: DockerRunner, runtime_id: str, state: FaultProxyState) -> None:
        self._runner = runner
        self.runtime_id = runtime_id
        self.state = state
        self.profile = FaultProfile.model_validate(state.profile)
        self._final: FaultEventLog | None = None

    def __repr__(self) -> str:
        return f"FaultProxyHandle(service={self.service!r}, container={self.container!r})"

    @property
    def service(self) -> str:
        return self.state.service

    @property
    def container(self) -> str:
        return self.state.container

    @property
    def fingerprint(self) -> str:
        return self.state.fingerprint

    @property
    def detached(self) -> bool:
        return self._final is not None

    async def begin_attempt(self, attempt: int) -> None:
        """Start attempt ``attempt``: per-attempt counters and sequence numbers restart."""
        if self._final is not None:
            raise ConflictError("the fault proxy was detached", details={"service": self.service})
        await proxy_control(self._runner, self.container, ["attempt", str(int(attempt))])

    async def event_log(self) -> FaultEventLog:
        """Every recorded decision so far (``bugclone.fault-events.v1``)."""
        if self._final is not None:
            return self._final
        return await fetch_event_log(self._runner, self.container)

    async def events(self) -> list[FaultEvent]:
        return list((await self.event_log()).events)

    async def detach(self) -> FaultEventLog:
        """Remove the proxy and give the service its name back; returns the final event log."""
        if self._final is None:
            log = await detach_fault_proxy(self._runner, self.runtime_id, self.service)
            self._final = log or FaultEventLog(profile_fingerprint=self.fingerprint)
        return self._final


async def proxy_control(runner: DockerRunner, container: str, args: list[str], *, timeout_s: float = 60.0) -> Any:
    res = await runner.docker.run(
        ["exec", container, "python", "-I", FAULT_PROXY_PROGRAM, "ctl", *args],
        timeout_s=timeout_s,
        max_output=MAX_EVENT_OUTPUT,
    )
    if res.stdout_truncated:
        raise BackendUnavailableError("fault proxy answer is too large", details={"container": container})
    try:
        answer = json.loads(res.text().strip().splitlines()[-1] if res.text().strip() else "{}")
    except ValueError:
        answer = {}
    if not res.ok or not isinstance(answer, dict) or not answer.get("ok"):
        raise BackendUnavailableError(
            "fault proxy control request failed",
            details={"op": args[0], "exit_code": res.returncode, "error": str(answer.get("error", ""))[:200]},
        )
    return answer


async def fetch_event_log(runner: DockerRunner, container: str) -> FaultEventLog:
    answer = await proxy_control(runner, container, ["events"])
    try:
        return FaultEventLog.model_validate(answer.get("log"))
    except Exception as exc:
        raise BackendUnavailableError(
            "fault proxy returned an invalid event log", details={"error": type(exc).__name__}
        ) from None


async def _endpoint(runner: DockerRunner, container: str, network: str) -> tuple[list[str], str]:
    """The container's aliases and IPv4 address on ``network``."""
    res = await runner.docker.run(
        ["container", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container], timeout_s=30
    )
    try:
        networks = json.loads(res.text().strip() or "{}") if res.ok else {}
    except ValueError:
        networks = {}
    entry = (networks or {}).get(network) or {}
    aliases = [str(a) for a in (entry.get("Aliases") or []) if isinstance(a, str) and a]
    return sorted(set(aliases)), str(entry.get("IPAddress") or "")


async def _reconnect(runner: DockerRunner, network: str, container: str, aliases: list[str]) -> None:
    await runner.docker.run(["network", "disconnect", "--force", network, container], timeout_s=60)
    args = ["network", "connect"]
    for alias in aliases:
        args += ["--alias", alias]
    res = await runner.docker.run([*args, network, container], timeout_s=60)
    if not res.ok:
        raise BackendUnavailableError(
            "could not reconnect the target service to the sandbox network",
            details={"exit_code": res.returncode, "stderr_tail": res.err_text(300)},
        )


async def _wait_ready(runner: DockerRunner, container: str) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    last = "not ready"
    while time.monotonic() < deadline:
        state = await runner.docker.run(
            ["container", "inspect", "--format", "{{.State.Running}}", container], timeout_s=30
        )
        if state.ok and state.text().strip() == "false":
            last = "proxy exited"
            break
        try:
            answer = await proxy_control(runner, container, ["health"], timeout_s=20)
        except BackendUnavailableError:
            answer = {}
        if answer.get("upstream") is True:
            return
        last = "upstream unreachable" if answer else "control socket not ready"
        await asyncio.sleep(0.25)
    logs = await runner.docker.run(["logs", "--tail", "20", container], timeout_s=30)
    raise BackendUnavailableError(
        "fault proxy did not become ready",
        details={"reason": last, "log_tail": (logs.text() + logs.err_text(800))[-800:]},
    )


async def attach_fault_proxy(runner: DockerRunner, runtime_id: str, profile: Any) -> FaultProxyHandle:
    record = runner._record(runtime_id)
    if record.static_hosts:
        # A proxy takes over the service name with a network alias; the hardened profile resolves
        # names through static /etc/hosts entries, so the proxy would silently see no traffic.
        raise UnsupportedError(
            "fault proxies are not supported on the hardened profile (service names are static under gVisor)",
            details={"remediation": "run fault experiments on the local_trusted profile"},
        )
    declared = declared_profile(profile)
    runner._require_ready(record)
    service = runner._service(record, declared.target_service)
    port = fault_proxy_port(record.manifest.services, declared)
    if port is None:
        raise ValidationFailedError(
            "the target service has no internal_port; the fault profile must name the port",
            details={"service": service.name},
        )
    if service.name in record.fault_proxies:
        raise ConflictError("a fault proxy already fronts this service", details={"service": service.name})
    document = compile_runtime_profile(declared)
    image = runner.fault_proxy_image
    if not await runner.image_present(image):
        raise UnsupportedError(
            f"fault proxy image {image} is not available",
            details={"image": image, "remediation": "python -m bugclone_runner images build --image fault-proxy"},
        )
    async with runner._lock(runtime_id):
        # Checked again under the sandbox lock: two concurrent attaches must not both pass the check above.
        if service.name in runner._record(runtime_id).fault_proxies:
            raise ConflictError("a fault proxy already fronts this service", details={"service": service.name})
        target = await runner._service_container_id(record, service.name)
        if target is None:
            raise BackendUnavailableError(
                "the target service has no running container", details={"service": service.name}
            )
        aliases, address = await _endpoint(runner, target, record.network_name)
        origin = origin_alias(service.name)
        name = f"{record.project_name}-faultproxy-{service.name}-{secrets.token_hex(2)}"
        argv = [
            "run",
            "--detach",
            "--name",
            name,
            *runner._executor_hardening(record),
            *runner._label_args(record, ROLE_FAULT_PROXY),
            "--label",
            f"{LABEL_SERVICE}={service.name}",
            "--network-alias",
            service.name,
            "--read-only",
            "--tmpfs",
            f"{CONTAINER_TMP}:rw,noexec,nosuid,size=8m",
            "--memory",
            PROXY_MEMORY,
            "--cpus",
            PROXY_CPUS,
            "--pids-limit",
            PROXY_PIDS,
            "--user",
            f"{EXECUTOR_UID}:{EXECUTOR_UID}",
            image,
            "serve",
            "--listen",
            f"0.0.0.0:{port}",
            "--upstream",
            f"{origin}:{port}",
            "--profile-json",
            json.dumps(document, separators=(",", ":"), sort_keys=True),
        ]
        try:
            await _reconnect(runner, record.network_name, target, [origin])
            _, new_address = await _endpoint(runner, target, record.network_name)
            started = await runner.docker.run(argv, timeout_s=120)
            if not started.ok:
                raise BackendUnavailableError(
                    "fault proxy container failed to start",
                    details={"exit_code": started.returncode, "stderr_tail": started.err_text(400)},
                )
            await _wait_ready(runner, name)
        except BaseException:
            await asyncio.shield(_rollback(runner, record, name, target, aliases or [service.name]))
            raise
        state = FaultProxyState(
            service=service.name,
            container=name,
            port=port,
            origin_alias=origin,
            aliases=aliases,
            readdressed=bool(address) and new_address != address,
            profile=declared.model_dump(mode="json"),
            fingerprint=declared.fingerprint(),
        )
        current = runner._record(runtime_id)
        current.fault_proxies[service.name] = state
        write_record(runner.home, current)
    return FaultProxyHandle(runner, runtime_id, state)


async def _rollback(runner: DockerRunner, record: SandboxRecord, name: str, target: str, aliases: list[str]) -> None:
    await runner.docker.run(["rm", "--force", name], timeout_s=60)
    try:
        await _reconnect(runner, record.network_name, target, aliases)
    except BackendUnavailableError:
        pass  # cleanup removes the sandbox; nothing else is left to restore


async def detach_fault_proxy(runner: DockerRunner, runtime_id: str, service: str) -> FaultEventLog | None:
    """Remove the proxy of ``service`` and restore the target's aliases; ``None`` without a proxy.

    The final event log is fetched first; if the proxy cannot answer any more, the proxy is still
    removed and the error is raised after the target was restored."""
    record = runner._record(runtime_id)
    state = record.fault_proxies.get(service)
    if state is None:
        return None
    log: FaultEventLog | None = None
    failure: BackendUnavailableError | None = None
    async with runner._lock(runtime_id):
        try:
            log = await fetch_event_log(runner, state.container)
        except BackendUnavailableError as exc:
            failure = exc
        await runner.docker.run(["rm", "--force", state.container], timeout_s=60)
        target = await runner._service_container_id(record, service)
        if target is not None:
            await _reconnect(runner, record.network_name, target, state.aliases or [service])
        current = runner._record(runtime_id)
        current.fault_proxies.pop(service, None)
        write_record(runner.home, current)
    if failure is not None:
        raise failure
    return log


async def begin_fault_attempt(
    runner: DockerRunner, runtime_id: str, services: Sequence[str] | None = None
) -> dict[str, Any]:
    """Start the next attempt on every placed proxy of the sandbox (their per-attempt counters, seeded
    draws and sequence numbers restart). The attempt number is kept in the sandbox record, so it is never
    reused inside one sandbox, also after a launcher restart. Returns ``{"attempt": n | None, "services"}``;
    without proxies nothing is sent and ``attempt`` is ``None``. ``services`` limits the call to the proxies
    in front of those services (other proxies, e.g. one an experiment attached, keep their own attempts)."""
    async with runner._lock(runtime_id):
        record = runner._record(runtime_id)
        wanted = None if services is None else set(services)
        states = [s for name, s in sorted(record.fault_proxies.items()) if wanted is None or name in wanted]
        if not states:
            return {"attempt": None, "services": []}
        number = record.fault_attempt + 1
        record.fault_attempt = number
        write_record(runner.home, record)
    for state in states:
        await proxy_control(runner, state.container, ["attempt", str(number)])
    return {"attempt": number, "services": [state.service for state in states]}


async def fault_event_logs(runner: DockerRunner, runtime_id: str) -> dict[str, FaultEventLog]:
    """The ``bugclone.fault-events.v1`` log of every placed proxy, by target service."""
    record = runner._record(runtime_id)
    return {
        service: await fetch_event_log(runner, state.container)
        for service, state in sorted(record.fault_proxies.items())
    }
