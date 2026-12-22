# SPDX-License-Identifier: Apache-2.0
"""Local Docker sandbox runner (implements ``bugclone_domain.protocols.Runner``; guide §6).

Every sandbox is a generated compose project ``bc-<runtime8>`` on its own internal network
``bc-<runtime8>-net`` (no egress, no published ports, no host paths). Images are built from a
sanitized copy of the snapshot with ``--network none`` unless dependency egress was approved.
Executors (runner image, browser image) are separate hardened containers that join the sandbox
network; plan and context are delivered with ``docker cp`` into the *created* container and the
receipt is copied back out - nothing from the host is bind-mounted anywhere.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import RunProfile, SandboxState, SupportLevel
from bugclone_domain.errors import (
    BackendUnavailableError,
    ConflictError,
    PolicyDeniedError,
    UnsupportedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import (
    ApprovedLaunchManifest,
    CleanupReceipt,
    HealthcheckKind,
    LaunchManifest,
    LeaseToken,
    RuntimeRef,
    ServiceRole,
    ServiceSpec,
)
from bugclone_domain.models.oracle import ExecutionReceipt, InfraStatus
from bugclone_domain.models.platform import CapabilityReport
from bugclone_domain.protocols import ExecutionLimits
from bugclone_runner.browser_engines import EngineReport, parse_probe, unavailable_report
from bugclone_runner.build_context import (
    BuildContextError,
    dockerfile_base_images,
    resolve_inside,
    stage_build_context,
)
from bugclone_runner.compose_render import (
    DEFAULT_HARDENED_SUBNET_POOL,
    hardened_subnet_candidates,
    render_compose,
    runtime_labels,
    static_addresses,
)
from bugclone_runner.constants import (
    CONTAINER_TMP,
    CONTEXT_PATH,
    EXECUTOR_UID,
    HARDENED_OCI_RUNTIME,
    IN_DIR,
    LABEL_EXECUTOR_ID,
    LABEL_EXPIRES_AT,
    LABEL_ROLE,
    LABEL_RUNTIME_ID,
    OUT_DIR,
    PLAN_PATH,
    RECEIPT_PATH,
    ROLE_BROWSER,
    ROLE_BUILD,
    ROLE_EXECUTOR,
    ROLE_LEASE,
    ROLE_PROBE,
    UI_PLAN_PATH,
    UI_RESULT_PATH,
)
from bugclone_runner.context import SandboxContext
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.envs import ActorCredentialSource, EnvValueSource, is_postgres
from bugclone_runner.evidence import ArtifactSink
from bugclone_runner.fault_proxies import (
    FaultProxyHandle,
    attach_fault_proxy,
    begin_fault_attempt,
    fault_event_logs,
)
from bugclone_runner.naming import built_image_tag, epoch_seconds, from_epoch_seconds, network_name, project_name
from bugclone_runner.policy import validate_launch_manifest
from bugclone_runner.proc import ProcResult
from bugclone_runner.receipts import infra_error_receipt, parse_ui_result, tail_excerpt, utcnow
from bugclone_runner.runner_base import SandboxRunnerBase
from bugclone_runner.sandbox_state import (
    COMPOSE_FILE,
    STATE_FILE,
    TOMBSTONE_FILE,
    SandboxRecord,
    list_records,
    sandbox_dir,
    sandboxes_root,
    write_record,
    write_tombstone,
)
from bugclone_runner.segments import Segment, ui_plan_document
from bugclone_runner.settings import default_browser_image, default_fault_proxy_image, default_runner_image
from bugclone_runner.tario import ArchiveError, build_tar, extract_regular_files, read_single_file

#: Environment override of the hardened profile's subnet pool (an IPv4 network of /23 or larger).
ENV_HARDENED_SUBNET_POOL = "BUGCLONE_HARDENED_SUBNET_POOL"
HARDENED_SUBNET_ATTEMPTS = 8
_RUNNING_STATES = {"running"}
_DEAD_STATES = {"exited", "dead", "removing"}
_PRESERVED_ON_CLEANUP = {"logs", TOMBSTONE_FILE}
TOMBSTONE_RETENTION = timedelta(days=7)
# browser-runner CLI contract (packages/browser-runner/src/cli.ts)
BROWSER_EXIT_OK = 0
BROWSER_EXIT_INFRA = 2
BROWSER_RESULT_EXIT_CODES = (BROWSER_EXIT_OK, BROWSER_EXIT_INFRA)
BROWSER_MIN_TIMEOUT_MS = 1_000
BROWSER_MAX_TIMEOUT_MS = 3_600_000
SCREENSHOT_MEDIA_TYPE = "image/png"


_IMAGE_REF = re.compile(r"^[a-z0-9][A-Za-z0-9._/:@\-]{0,254}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def _repository(ref: str) -> str:
    """Repository of an image reference without tag or digest, with Docker Hub's implicit prefixes."""
    name = ref.split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        name = name[: len(name) - len(last)] + last.split(":", 1)[0]
    first = name.split("/", 1)[0]
    if "/" not in name:
        name = f"docker.io/library/{name}"
    elif "." not in first and ":" not in first and first != "localhost":
        name = f"docker.io/{name}"
    return name


class DockerRunner(SandboxRunnerBase):
    """Docker Compose v2 sandbox runner driven through the ``docker`` CLI."""

    backend = "docker"

    def __init__(
        self,
        *,
        home: Path,
        executor_id: str = "local-docker",
        runner_image: str | None = None,
        browser_image: str | None = None,
        docker: DockerCLI | None = None,
        env_values: EnvValueSource | None = None,
        actor_credentials: ActorCredentialSource | None = None,
        build_timeout_s: float = 1800.0,
        up_timeout_s: float = 600.0,
        executor_memory_mib: int = 512,
        executor_cpus: float = 1.0,
        executor_pids: int = 256,
        browser_memory_mib: int = 2048,
        browser_shm_mib: int = 512,
        max_artifact_bytes: int = 64 * 1024 * 1024,
        receipt_log_bytes: int = 16 * 1024,
        artifact_sink: ArtifactSink | None = None,
        fault_proxy_image: str | None = None,
    ) -> None:
        super().__init__(
            home=home,
            executor_id=executor_id,
            env_values=env_values,
            actor_credentials=actor_credentials,
            receipt_log_bytes=receipt_log_bytes,
        )
        self.runner_image = runner_image or default_runner_image()
        self.browser_image = browser_image or default_browser_image()
        self.docker = docker or DockerCLI()
        self.build_timeout_s = build_timeout_s
        self.up_timeout_s = up_timeout_s
        self.executor_memory_mib = executor_memory_mib
        self.executor_cpus = executor_cpus
        self.executor_pids = executor_pids
        self.browser_memory_mib = browser_memory_mib
        self.browser_shm_mib = browser_shm_mib
        self.max_artifact_bytes = max_artifact_bytes
        self.artifact_sink = artifact_sink
        self.fault_proxy_image = fault_proxy_image or default_fault_proxy_image()
        self._engine_reports: dict[str, EngineReport] = {}

    # =========================================================================== preflight
    async def preflight(self) -> list[CapabilityReport]:
        """docker CLI + engine, Compose v2, runner/browser images, runsc (hardened), rootless."""
        reports: list[CapabilityReport] = []
        version = await self.docker.run(["version", "--format", "{{json .}}"], timeout_s=30)
        if version.returncode == 127:
            return [
                CapabilityReport(
                    component="docker-cli",
                    level=SupportLevel.BLOCKED,
                    detail="docker CLI not found on PATH",
                    remediation="Install Docker Engine or Docker Desktop and make `docker` available on PATH",
                )
            ]
        try:
            server = (json.loads(version.text() or "{}") or {}).get("Server") or {}
        except (ValueError, AttributeError):
            server = {}
        if not version.ok or not server:
            return [
                CapabilityReport(
                    component="docker-engine",
                    level=SupportLevel.BLOCKED,
                    detail="Docker engine is not reachable",
                    remediation="Start Docker Desktop / dockerd and check DOCKER_HOST or the docker context",
                )
            ]
        os_name = str(server.get("Os", ""))
        reports.append(
            CapabilityReport(
                component="docker-engine",
                level=SupportLevel.SUPPORTED if os_name == "linux" else SupportLevel.BLOCKED,
                detail=f"engine os={os_name}",
                version=str(server.get("Version", "")) or None,
                remediation=None if os_name == "linux" else "Switch Docker to Linux containers",
            )
        )
        compose = await self.docker.run(["compose", "version", "--short"], timeout_s=30)
        compose_version = compose.text().strip().lstrip("v")
        major = int(compose_version.split(".", 1)[0]) if compose.ok and compose_version[:1].isdigit() else 0
        reports.append(
            CapabilityReport(
                component="docker-compose",
                level=SupportLevel.SUPPORTED if major >= 2 else SupportLevel.BLOCKED,
                detail="Compose v2+ plugin" if major >= 2 else "Compose v2 plugin not found",
                version=compose_version or None,
                remediation=None if major >= 2 else "Install the Docker Compose v2 plugin (`docker compose`)",
            )
        )
        for component, image, remediation in (
            ("runner-image", self.runner_image, "python -m bugclone_runner images build"),
            ("browser-image", self.browser_image, "build the browser-runner image (packages/browser-runner)"),
            ("fault-proxy-image", self.fault_proxy_image, "python -m bugclone_runner images build --image fault-proxy"),
        ):
            present = await self._image_present(image)
            reports.append(
                CapabilityReport(
                    component=component,
                    level=SupportLevel.SUPPORTED if present else SupportLevel.BLOCKED,
                    detail=f"{image} {'present' if present else 'missing'}",
                    remediation=None if present else remediation,
                )
            )
        info = await self._engine_info()
        has_runsc = HARDENED_OCI_RUNTIME in (info.get("Runtimes") or {})
        reports.append(
            CapabilityReport(
                component="runsc",
                level=SupportLevel.SUPPORTED if has_runsc else SupportLevel.BLOCKED,
                detail="gVisor runtime registered (hardened profile available)"
                if has_runsc
                else "gVisor runsc runtime not registered: hardened profile unavailable (no fallback)",
                remediation=None
                if has_runsc
                else "Install gVisor (runsc) on a dedicated Linux runner and register it in daemon.json runtimes",
            )
        )
        rootless = any("rootless" in str(opt) for opt in (info.get("SecurityOptions") or []))
        reports.append(
            CapabilityReport(
                component="rootless-engine",
                level=SupportLevel.SUPPORTED if rootless else SupportLevel.EXPERIMENTAL,
                detail="rootless Docker engine" if rootless else "rootful engine: trusted local profile only",
                remediation=None if rootless else "Use rootless Docker or the hardened profile for untrusted code",
            )
        )
        return reports

    async def _image_present(self, image: str) -> bool:
        return await self.image_present(image)

    async def image_present(self, ref: str) -> bool:
        """Whether the image ``ref`` exists in the local engine (never pulls)."""
        if not _IMAGE_REF.fullmatch(ref):
            return False
        return (await self.docker.run(["image", "inspect", "--format", "{{.Id}}", ref], timeout_s=30)).ok

    async def image_digest(self, ref: str) -> str | None:
        """Registry content digest (``sha256:<hex>``) of the local image ``ref``, for portable pins.

        A digest-pinned ``ref`` (``name@sha256:...``) yields its own digest when the image is present.
        Otherwise the ``RepoDigests`` entry of the ref's repository is used (the first entry when none
        matches). ``None`` when the image is absent or the engine reports no repository digest (the
        classic image store does not give one to a locally built image; its local id is not a portable
        reference)."""
        if not _IMAGE_REF.fullmatch(ref):
            return None
        res = await self.docker.run(["image", "inspect", "--format", "{{json .RepoDigests}}", ref], timeout_s=30)
        if not res.ok:
            return None
        if "@" in ref:
            pinned = ref.rsplit("@", 1)[1]
            return pinned if _DIGEST.fullmatch(pinned) else None
        try:
            entries = json.loads(res.text().strip() or "null") or []
        except ValueError:
            return None
        digests = [str(e) for e in entries if isinstance(e, str) and "@" in e]
        repository = _repository(ref)
        ordered = [d for d in digests if _repository(d.split("@", 1)[0]) == repository] + digests
        for entry in ordered:
            digest = entry.rsplit("@", 1)[1]
            if _DIGEST.fullmatch(digest):
                return digest
        return None

    async def _engine_info(self) -> dict[str, Any]:
        result = await self.docker.run(["info", "--format", "{{json .}}"], timeout_s=30)
        if not result.ok:
            return {}
        try:
            data = json.loads(result.text() or "{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    # =========================================================================== provision
    async def provision(
        self, manifest: ApprovedLaunchManifest, lease: LeaseToken, *, snapshot_dir: Path | None = None
    ) -> RuntimeRef:
        """Build (offline unless approved), start, health-check and lease a fresh sandbox.

        Raises ``PolicyDeniedError`` for policy violations (incl. hardened without runsc),
        ``UnsupportedError`` for the cluster profile, ``ConflictError`` for an expired lease and
        typed errors for build/start failures - after cleaning up everything that was created.
        An unhealthy start returns status ``UNHEALTHY`` (FR-14) and keeps the sandbox for log
        collection; the caller must call :meth:`cleanup`.
        """
        m = manifest.manifest
        decision = validate_launch_manifest(m)
        if not decision.allowed:
            raise PolicyDeniedError(
                "launch manifest violates the sandbox policy",
                details={"violations": [v.model_dump() for v in decision.violations]},
            )
        if m.runtime.profile is RunProfile.CLUSTER:
            raise UnsupportedError(
                "the cluster profile is executed by KubernetesRunner, not the local Docker runner",
                details={"remediation": "use bugclone_runner.KubernetesRunner for cluster manifests"},
            )
        if m.runtime.allow_egress:
            raise PolicyDeniedError(
                "execution egress allowlists need an egress proxy that the local Docker runner does not provide",
                details={"remediation": "remove runtime.allow_egress or use HTTP mocks inside the sandbox"},
            )
        now = utcnow()
        if lease.expires_at <= now:
            raise ConflictError("lease expired before provisioning", details={"lease_id": lease.lease_id})
        if m.runtime.profile is RunProfile.HARDENED:
            info = await self._engine_info()
            if HARDENED_OCI_RUNTIME not in (info.get("Runtimes") or {}):
                raise PolicyDeniedError(
                    "hardened profile requires the runsc (gVisor) runtime; refusing to fall back",
                    details={"remediation": "register runsc in the Docker daemon or change the profile with approval"},
                )
        needs_build = any(s.build_context_ref for s in m.services)
        if needs_build and snapshot_dir is None:
            raise ValidationFailedError("manifest builds from source but no snapshot_dir was provided")

        runtime_id = await self._new_runtime_id()
        expires_at = now + timedelta(seconds=m.runtime.ttl_seconds)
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
            network_name=network_name(runtime_id),
        )
        write_record(self.home, record)
        started = time.monotonic()
        try:
            if needs_build:
                assert snapshot_dir is not None
                record.built_images = await self._build_images(record, snapshot_dir)
                write_record(self.home, record)
            build_s = time.monotonic() - started
            held = set(m.held_services)
            # FP-06: held services (the application of a composite dataset) are created only when
            # start_services() is called, after the load barrier was released.
            first = [s.name for s in m.services if s.name not in held] if held else []
            up = await self._compose_up(record, first)
            if not up.ok:
                self._write_log(record, "compose-up.log", up.stdout + up.stderr)
                raise BackendUnavailableError(
                    "sandbox services failed to start",
                    details={"timed_out": up.timed_out, "log": str(sandbox_dir(self.home, runtime_id) / "logs")},
                )
            health = await self._wait_healthy(record, only=set(first) if held else None)
            record.health = health
            healthy = all(h.get("healthy") for h in health.values())
            record.status = SandboxState.READY if healthy else SandboxState.UNHEALTHY
            record.endpoints = self._endpoints(m)
            write_record(self.home, record)
            if healthy:
                # Approved FP-14 proxies of the launch manifest are placed once the services are up.
                for proxy in m.fault_proxies:
                    await self.attach_fault_proxy(runtime_id, proxy)
        except BaseException:
            await asyncio.shield(self.cleanup(runtime_id, "provision_failed"))
            raise
        return RuntimeRef(
            runtime_id=runtime_id,
            run_id=m.run_id,
            status=record.status,
            network_name=record.network_name,
            endpoints=record.endpoints,
            expires_at=expires_at,
            resource_usage={
                "cpu_cores": m.runtime.cpu_cores,
                "memory_mib": m.runtime.memory_mib,
                "pids": m.runtime.pids,
                "disk_mib": m.runtime.disk_mib,
                "disk_enforced": False,
                "services": len(m.services),
                "build_seconds": round(build_s, 3),
                "startup_seconds": round(time.monotonic() - started, 3),
                "health": health,
            },
            executor_id=self.executor_id,
        )

    async def _compose_up(self, record: SandboxRecord, services: list[str]) -> ProcResult:
        """``compose up`` of a new sandbox. The hardened profile first picks a free /24 subnet (Docker
        rejects one overlapping an existing network) and records the static service addresses."""
        argv = ["up", "--detach", "--no-build", "--pull", "missing", "--remove-orphans", *services]
        if record.manifest.runtime.profile is not RunProfile.HARDENED:
            return await self.docker.compose(
                record.project_name, self._write_compose(record), argv, timeout_s=self.up_timeout_s
            )
        names = [s.name for s in record.manifest.services]
        pool = os.environ.get(ENV_HARDENED_SUBNET_POOL) or DEFAULT_HARDENED_SUBNET_POOL
        up: ProcResult | None = None
        for subnet in hardened_subnet_candidates(pool, count=HARDENED_SUBNET_ATTEMPTS):
            record.subnet = subnet
            record.static_hosts = static_addresses(subnet, names)
            write_record(self.home, record)
            compose_path = self._write_compose(record)
            up = await self.docker.compose(record.project_name, compose_path, argv, timeout_s=self.up_timeout_s)
            if up.ok or "overlap" not in (up.stdout + up.stderr).decode("utf-8", errors="replace").lower():
                return up
            await self.docker.compose(
                record.project_name, compose_path, ["down", "--volumes", "--remove-orphans"], timeout_s=120
            )
        assert up is not None
        return up

    async def _new_runtime_id(self) -> str:
        for _ in range(8):
            runtime_id = new_id()
            existing = await self.docker.run(["network", "inspect", network_name(runtime_id)], timeout_s=30)
            if not existing.ok and not sandbox_dir(self.home, runtime_id).exists():
                return str(runtime_id)
        raise BackendUnavailableError("could not allocate a unique sandbox name")

    def _label_args(self, record: SandboxRecord, role: str, *, expires_at: datetime | None = None) -> list[str]:
        labels = runtime_labels(
            record.manifest,
            runtime_id=record.runtime_id,
            executor_id=self.executor_id,
            expires_at=expires_at or record.expires_at,
            lease_id=record.lease.lease_id if record.lease else None,
        )
        labels[LABEL_ROLE] = role
        out: list[str] = []
        for key, value in sorted(labels.items()):
            out += ["--label", f"{key}={value}"]
        return out

    async def _build_images(self, record: SandboxRecord, snapshot_dir: Path) -> dict[str, str]:
        """Build each source service from a sanitized copy of its context (TH-02, T-31)."""
        built: dict[str, str] = {}
        directory = sandbox_dir(self.home, record.runtime_id)
        m = record.manifest
        network = "default" if m.build_egress_allowed else "none"
        for svc in m.services:
            if not svc.build_context_ref:
                continue
            try:
                source = resolve_inside(snapshot_dir, svc.build_context_ref)
                staged = stage_build_context(source, directory / "build" / svc.name)
                dockerfile = resolve_inside(staged.path, svc.dockerfile or "Dockerfile")
            except BuildContextError as exc:
                raise PolicyDeniedError(f"build context for service {svc.name!r} rejected: {exc}") from exc
            if not dockerfile.is_file():
                raise ValidationFailedError(f"Dockerfile for service {svc.name!r} not found in its build context")
            await self._pull_base_images(record, svc.name, dockerfile)
            argv = [
                "build",
                "--network",
                network,
                "--tag",
                built_image_tag(record.runtime_id, svc.name),
                "--file",
                str(dockerfile),
                *self._label_args(record, ROLE_BUILD),
                str(staged.path),
            ]
            result = await self.docker.run(argv, timeout_s=self.build_timeout_s, max_output=4 * 1024 * 1024)
            self._write_log(record, f"build-{svc.name}.log", result.stdout + result.stderr)
            if not result.ok:
                raise ValidationFailedError(
                    f"image build failed for service {svc.name!r}",
                    details={
                        "service": svc.name,
                        "timed_out": result.timed_out,
                        "build_network": network,
                        "build_log": str(directory / "logs" / f"build-{svc.name}.log"),
                    },
                )
            built[svc.name] = built_image_tag(record.runtime_id, svc.name)
        return built

    async def _pull_base_images(self, record: SandboxRecord, service: str, dockerfile: Path) -> None:
        """Pull missing ``FROM`` images through the daemon before the build.

        BuildKit fetches registry tokens on the client side (the CLI session), which fails when the
        worker reaches only the runner host (Helm worker NetworkPolicy); a daemon-side pull puts the
        image in the runner host's store and BuildKit resolves it locally. This does not widen egress:
        the daemon fetched base images before as well, the build's ``--network`` governs RUN steps.
        A failed pull is logged and left to the build, which reports the real error."""
        try:
            text = await asyncio.to_thread(dockerfile.read_text, encoding="utf-8", errors="replace")
        except OSError:
            return
        log = b""
        for image in dockerfile_base_images(text):
            if await self._image_present(image):
                continue
            pulled = await self.docker.run(["pull", image], timeout_s=self.build_timeout_s, max_output=256 * 1024)
            log += (
                f"$ docker pull {image} -> exit {pulled.returncode}\n".encode()
                + pulled.stdout[-4096:]
                + pulled.stderr[-4096:]
            )
        if log:
            self._write_log(record, f"pull-{service}.log", log)

    def _write_log(self, record: SandboxRecord, name: str, data: bytes, limit: int = 256 * 1024) -> None:
        logs = sandbox_dir(self.home, record.runtime_id) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / name).write_text(self._redact(record, tail_excerpt(data, limit)), encoding="utf-8")

    def _write_compose(self, record: SandboxRecord) -> Path:
        directory = sandbox_dir(self.home, record.runtime_id)
        env_files: dict[str, str] = {}
        m = record.manifest
        for svc in m.services:
            values = self.env.injected_env(record.runtime_id, m, svc)
            if not values:
                continue
            env_dir = directory / "env"
            env_dir.mkdir(parents=True, exist_ok=True)
            path = env_dir / f"{svc.name}.env"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                for key, value in values.items():
                    fh.write(f"{key}={value}\n")
            env_files[svc.name] = f"env/{svc.name}.env"
        doc = render_compose(
            m,
            runtime_id=record.runtime_id,
            executor_id=self.executor_id,
            expires_at=record.expires_at,
            built_images=record.built_images,
            env_files=env_files,
            lease_id=record.lease.lease_id if record.lease else None,
            subnet=record.subnet,
        )
        path = directory / COMPOSE_FILE
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8", newline="\n")
        return path

    @staticmethod
    def _endpoints(m: LaunchManifest) -> dict[str, str]:
        endpoints: dict[str, str] = {}
        for svc in m.services:
            if svc.role is ServiceRole.TARGET_DATABASE and is_postgres(svc):
                endpoints[svc.name] = f"postgresql://{svc.name}:{svc.internal_port or 5432}"
            elif svc.internal_port:
                http_like = svc.role in (ServiceRole.BACKEND, ServiceRole.FRONTEND, ServiceRole.MOCK) or (
                    svc.healthcheck.kind is HealthcheckKind.HTTP_READY
                )
                endpoints[svc.name] = f"{'http' if http_like else 'tcp'}://{svc.name}:{svc.internal_port}"
        return endpoints

    # =========================================================================== health
    def _compose_path(self, record: SandboxRecord) -> Path:
        return sandbox_dir(self.home, record.runtime_id) / COMPOSE_FILE

    async def _service_states(self, record: SandboxRecord) -> dict[str, dict[str, Any]]:
        result = await self.docker.compose(
            record.project_name, self._compose_path(record), ["ps", "--all", "--format", "json"], timeout_s=60
        )
        if not result.ok:
            return {}
        text = result.text().strip()
        entries: list[Any] = []
        if text.startswith("["):
            try:
                entries = json.loads(text)
            except ValueError:
                entries = []
        else:
            for line in text.splitlines():
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    continue
        states: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if isinstance(entry, dict) and entry.get("Service"):
                states[str(entry["Service"])] = {
                    "state": str(entry.get("State", "")).lower(),
                    "exit_code": entry.get("ExitCode"),
                    "id": entry.get("ID"),
                }
        return states

    async def _running_services(self, record: SandboxRecord) -> set[str]:
        states = await self._service_states(record)
        return {name for name, st in states.items() if st.get("state") in _RUNNING_STATES}

    # =========================================================================== held services (FP-06)
    async def start_services(self, runtime_id: str, services: list[str] | None = None) -> dict[str, dict[str, Any]]:
        """Start held services (default: all of them) and wait for their health checks.

        Only services of ``LaunchManifest.held_services`` can be started or stopped later. Raises
        ``BackendUnavailableError`` when a service does not start or does not become healthy (the
        sandbox stays for log collection)."""
        record = self._record(runtime_id)
        self._require_ready(record)
        names = self._held(record, services)
        async with self._lock(runtime_id):
            up = await self.docker.compose(
                record.project_name,
                self._compose_path(record),
                ["up", "--detach", "--no-build", "--no-deps", "--pull", "missing", *names],
                timeout_s=self.up_timeout_s,
            )
            if not up.ok:
                self._write_log(record, "compose-up-held.log", up.stdout + up.stderr)
                raise BackendUnavailableError(
                    "held services failed to start", details={"services": names, "timed_out": up.timed_out}
                )
            health = await self._wait_healthy(record, only=set(names))
        record.health = {**record.health, **health}
        write_record(self.home, record)
        unhealthy = sorted(name for name, h in health.items() if not h.get("healthy"))
        if unhealthy:
            raise BackendUnavailableError(
                "held services did not become healthy",
                details={"services": unhealthy, "remediation": "check the service health checks and logs"},
            )
        return health

    async def stop_services(self, runtime_id: str, services: list[str] | None = None) -> list[str]:
        """Stop held services (default: all of them); their containers stay for the next start."""
        record = self._record(runtime_id)
        self._require_ready(record)
        names = self._held(record, services)
        async with self._lock(runtime_id):
            down = await self.docker.compose(
                record.project_name, self._compose_path(record), ["stop", "--timeout", "10", *names], timeout_s=180
            )
        if not down.ok:
            raise BackendUnavailableError("held services failed to stop", details={"services": names})
        return names

    async def services_running(self, runtime_id: str, services: list[str] | None = None) -> bool:
        """Whether any of ``services`` (default: the held services) is running."""
        record = self._record(runtime_id)
        names = self._held(record, services)
        return bool(set(names) & await self._running_services(record))

    @staticmethod
    def _held(record: SandboxRecord, services: list[str] | None) -> list[str]:
        held = list(record.manifest.held_services)
        names = held if services is None else list(dict.fromkeys(services))
        outside = sorted(set(names) - set(held))
        if outside:
            raise ValidationFailedError(
                "only held services are started or stopped later", details={"services": outside}
            )
        return names

    async def _wait_healthy(self, record: SandboxRecord, *, only: set[str] | None = None) -> dict[str, dict[str, Any]]:
        """Run every service's HealthSpec concurrently; a crashed service fails fast (FR-14).

        ``only`` restricts the check to the services that were just started (held services, FP-06)."""
        m = record.manifest
        services = [s for s in m.services if only is None or s.name in only]
        results: dict[str, dict[str, Any]] = {
            s.name: {"healthy": False, "kind": s.healthcheck.kind.value} for s in services
        }
        probe_targets: list[dict[str, Any]] = []
        checks: list[asyncio.Task[None]] = []
        for svc in services:
            hc = svc.healthcheck
            port = hc.port or svc.internal_port
            if hc.kind in (HealthcheckKind.HTTP_READY, HealthcheckKind.TCP_READY) and port is None:
                results[svc.name].update(error="no_port")
            elif hc.kind is HealthcheckKind.HTTP_READY:
                path = hc.path if hc.path.startswith("/") else "/" + hc.path
                probe_targets.append({"name": svc.name, "kind": "http", "url": f"http://{svc.name}:{port}{path}"})
            elif hc.kind is HealthcheckKind.TCP_READY:
                probe_targets.append({"name": svc.name, "kind": "tcp", "host": svc.name, "port": port})
            elif hc.kind is HealthcheckKind.NONE:
                results[svc.name].update(healthy=True)
            else:
                checks.append(asyncio.create_task(self._exec_health(record, svc, results[svc.name])))
        probe_name = f"{record.project_name}-probe-{secrets.token_hex(3)}"
        if probe_targets:
            names = {t["name"] for t in probe_targets}
            timeout = max(s.healthcheck.timeout_s for s in m.services if s.name in names)
            interval = min(s.healthcheck.interval_s for s in m.services if s.name in names)
            checks.append(
                asyncio.create_task(self._probe(record, probe_name, probe_targets, timeout, interval, results))
            )
        if checks:
            watcher = asyncio.create_task(self._watch_exits(record, only=only))
            all_checks = asyncio.gather(*checks, return_exceptions=True)
            try:
                waiters: set[asyncio.Future[Any]] = {watcher, all_checks}
                done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                if watcher in done and not all_checks.done():
                    for name in watcher.result():
                        results.setdefault(name, {}).update(healthy=False, error="service_exited")
                    for task in checks:
                        task.cancel()
                    await asyncio.gather(*checks, return_exceptions=True)
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                if probe_targets:
                    await self.docker.run(["rm", "--force", probe_name], timeout_s=60)
        states = await self._service_states(record)
        for name, res in results.items():
            state = states.get(name, {}).get("state")
            if state not in _RUNNING_STATES:
                res.update(healthy=False, error=res.get("error") or "not_running", state=state)
        return results

    async def _watch_exits(self, record: SandboxRecord, *, only: set[str] | None = None) -> list[str]:
        while True:
            states = await self._service_states(record)
            exited = [
                name
                for name, st in states.items()
                if st.get("state") in _DEAD_STATES and (only is None or name in only)
            ]
            if exited:
                return exited
            await asyncio.sleep(1.0)

    def _exec_health_argv(self, record: SandboxRecord, svc: ServiceSpec) -> list[str] | None:
        hc = svc.healthcheck
        port = hc.port or svc.internal_port
        if hc.kind is HealthcheckKind.PG_READY:
            ep = self.env.database_endpoint(record.runtime_id, record.manifest, svc)
            # TCP check: the image's init-time server listens on the unix socket only.
            return ["pg_isready", "-q", "-h", "127.0.0.1", "-p", str(port or 5432), "-U", ep.user, "-d", ep.dbname]
        if hc.kind is HealthcheckKind.MYSQL_READY:
            return ["mysqladmin", "ping", "-h", "127.0.0.1", "-P", str(port or 3306), "--silent"]
        if hc.kind is HealthcheckKind.REDIS_READY:
            return ["redis-cli", "-h", "127.0.0.1", "-p", str(port or 6379), "ping"]
        if hc.kind is HealthcheckKind.MONGO_READY:
            return ["mongosh", "--quiet", "--port", str(port or 27017), "--eval", "db.adminCommand('ping').ok"]
        if hc.kind is HealthcheckKind.COMMAND:
            return list(hc.argv) if hc.argv else None
        return None

    async def _exec_health(self, record: SandboxRecord, svc: ServiceSpec, result: dict[str, Any]) -> None:
        argv = self._exec_health_argv(record, svc)
        if argv is None:
            result.update(healthy=False, error="no_health_command")
            return
        hc = svc.healthcheck
        deadline = time.monotonic() + hc.timeout_s
        attempts = 0
        while True:
            attempts += 1
            res = await self._exec_service(record, svc.name, argv, timeout_s=min(30.0, hc.timeout_s))
            if res.ok:
                result.update(healthy=True, attempts=attempts, error=None)
                return
            result.update(healthy=False, attempts=attempts, error="health_command_failed", exit_code=res.returncode)
            if attempts >= hc.retries or time.monotonic() + hc.interval_s > deadline:
                return
            await asyncio.sleep(hc.interval_s)

    def _executor_hardening(self, record: SandboxRecord) -> list[str]:
        args = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--network", record.network_name]
        if record.manifest.runtime.profile is RunProfile.HARDENED:
            args += ["--runtime", HARDENED_OCI_RUNTIME]
        for name, address in sorted(record.static_hosts.items()):
            args += ["--add-host", f"{name}:{address}"]
        return args

    async def _probe(
        self,
        record: SandboxRecord,
        name: str,
        targets: list[dict[str, Any]],
        timeout_s: float,
        interval_s: float,
        results: dict[str, dict[str, Any]],
    ) -> None:
        """HTTP/TCP health from inside the sandbox network via the runner image."""
        spec = json.dumps({"targets": targets, "timeout_s": timeout_s, "interval_s": interval_s})
        argv = [
            "run",
            "--rm",
            "--name",
            name,
            *self._executor_hardening(record),
            *self._label_args(record, ROLE_PROBE),
            "--read-only",
            "--tmpfs",
            f"{CONTAINER_TMP}:rw,noexec,nosuid,size=16m",
            "--memory",
            "256m",
            "--pids-limit",
            "64",
            "--user",
            f"{EXECUTOR_UID}:{EXECUTOR_UID}",
            "--entrypoint",
            "python",
            self.runner_image,
            "-m",
            "bugclone_runner.probe",
            "--spec",
            spec,
        ]
        res = await self.docker.run(argv, timeout_s=timeout_s + 60)
        lines = res.text().strip().splitlines()
        try:
            payload = json.loads(lines[-1]) if lines else {}
        except ValueError:
            payload = {}
        outcomes = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(outcomes, dict):
            error = "probe_unavailable" if not res.ok else "probe_output_invalid"
            for target in targets:
                results[target["name"]].update(healthy=False, error=error)
            return
        for target in targets:
            outcome = outcomes.get(target["name"]) or {}
            results[target["name"]].update(
                healthy=bool(outcome.get("healthy")),
                attempts=outcome.get("attempts"),
                status=outcome.get("status"),
                error=outcome.get("error"),
            )

    # =========================================================================== exec primitives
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
        args = ["exec", "-T"]
        if workdir:
            args += ["--workdir", workdir]
        for key, value in sorted((env or {}).items()):
            args += ["--env", f"{key}={value}"]
        return await self.docker.compose(
            record.project_name,
            self._compose_path(record),
            [*args, service, *argv],
            input_bytes=input_bytes,
            timeout_s=timeout_s,
            max_output=max_output,
        )

    async def _service_container_id(self, record: SandboxRecord, service: str) -> str | None:
        ps = await self.docker.compose(
            record.project_name, self._compose_path(record), ["ps", "--quiet", service], timeout_s=30
        )
        lines = ps.text().strip().splitlines() if ps.ok else []
        return lines[0].strip() if lines and lines[0].strip() else None

    # =========================================================================== fault proxies (FP-14)
    async def attach_fault_proxy(self, runtime_id: str, profile: Any) -> FaultProxyHandle:
        """Put a hardened fault proxy in front of ``profile.target_service`` (callers keep using the
        service's name and port). ``profile`` is a domain ``FaultProfile`` or its JSON mapping.

        Raises ``UnsupportedError`` when the fault-proxy image is missing (with the build command),
        ``ConflictError`` when the service already has a proxy, ``ValidationFailedError`` for an
        invalid profile or a service without a port."""
        return await attach_fault_proxy(self, runtime_id, profile)

    # ======================================================================= browser engines (FP-07)
    async def browser_engines(self, *, refresh: bool = False) -> EngineReport:
        """Which engines of the browser-runner image launch, with their exact versions.

        The image runs once per runner (cached per image digest) with ``--probe``: no network, read-only
        root filesystem, private ``/tmp``, every capability dropped, uid 10001. A missing image or a
        failing probe makes every engine unavailable with the exact image and the build command."""
        image = self.browser_image
        if not await self.image_present(image):
            return unavailable_report(
                image,
                f"browser image {image} is not present",
                "build it: docker build -f infrastructure/runner-images/browser-runner/Dockerfile --target runtime "
                f"-t {image} .",
            )
        digest = await self.image_digest(image)
        identity = await self.docker.run(["image", "inspect", "--format", "{{.Id}}", image], timeout_s=30)
        key = identity.text().strip() or image
        cached = self._engine_reports.get(key)
        if cached is not None and not refresh:
            return cached
        probe = await self.docker.run(
            [
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--tmpfs",
                f"{CONTAINER_TMP}:rw,nosuid,size=512m",
                "--shm-size",
                f"{self.browser_shm_mib}m",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--user",
                f"{EXECUTOR_UID}:{EXECUTOR_UID}",
                "--memory",
                f"{self.browser_memory_mib}m",
                "--pids-limit",
                "1024",
                "--label",
                f"{LABEL_EXECUTOR_ID}={self.executor_id}",
                image,
                "--probe",
            ],
            timeout_s=300,
            max_output=256 * 1024,
        )
        if probe.timed_out:
            return unavailable_report(image, "the browser probe timed out", "check the Docker engine resources")
        report = parse_probe(probe.text(), image=image, image_digest=digest)
        self._engine_reports[key] = report
        return report

    def fault_proxy(self, runtime_id: str, service: str) -> FaultProxyHandle | None:
        """Handle of the proxy in front of ``service`` (also after a launcher restart)."""
        state = self._record(runtime_id).fault_proxies.get(service)
        return None if state is None else FaultProxyHandle(self, runtime_id, state)

    def fault_proxies(self, runtime_id: str) -> list[FaultProxyHandle]:
        record = self._record(runtime_id)
        return [FaultProxyHandle(self, runtime_id, state) for _, state in sorted(record.fault_proxies.items())]

    async def begin_fault_attempt(self, runtime_id: str, services: Sequence[str] | None = None) -> dict[str, Any]:
        """Start the next attempt on the placed fault proxies (``fault_proxies.begin_fault_attempt``)."""
        return await begin_fault_attempt(self, runtime_id, services)

    async def fault_event_logs(self, runtime_id: str) -> dict[str, Any]:
        """The fault-event log of every placed fault proxy, by target service."""
        return await fault_event_logs(self, runtime_id)

    async def _container_workdir(self, record: SandboxRecord, service: str) -> str:
        ps = await self.docker.compose(
            record.project_name, self._compose_path(record), ["ps", "--quiet", service], timeout_s=30
        )
        ident = ps.text().strip().splitlines()[0] if ps.ok and ps.text().strip() else ""
        if not ident:
            return "/"
        res = await self.docker.run(["container", "inspect", "--format", "{{.Config.WorkingDir}}", ident], timeout_s=30)
        return (res.text().strip() if res.ok else "") or "/"

    def _container_name(self, record: SandboxRecord, kind: str) -> str:
        return f"{record.project_name}-{kind}{self._next_seq(record)}-{secrets.token_hex(2)}"

    async def _runner_segment(
        self,
        record: SandboxRecord,
        seg_plan: ExecutablePlan,
        context: SandboxContext,
        remaining_s: float,
        limits: ExecutionLimits,
    ) -> ExecutionReceipt:
        """Run one runner segment in a fresh hardened runner-image container."""
        started = utcnow()
        n_actions = len(seg_plan.setup) + len(seg_plan.actions) + len(seg_plan.observe)
        name = self._container_name(record, "exec")
        self._save_exchange(record, "plan.json", seg_plan.model_dump_json(indent=2).encode("utf-8"))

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

        create = [
            "create",
            "--name",
            name,
            *self._executor_hardening(record),
            *self._label_args(record, ROLE_EXECUTOR),
            "--read-only",
            "--tmpfs",
            f"{CONTAINER_TMP}:rw,noexec,nosuid,size=64m",
            "--volume",
            IN_DIR,
            "--volume",
            OUT_DIR,
            "--memory",
            f"{self.executor_memory_mib}m",
            "--memory-swap",
            f"{self.executor_memory_mib}m",
            "--cpus",
            str(self.executor_cpus),
            "--pids-limit",
            str(self.executor_pids),
            "--user",
            f"{EXECUTOR_UID}:{EXECUTOR_UID}",
            "--stop-timeout",
            "5",
            self.runner_image,
            "--plan",
            PLAN_PATH,
            "--context",
            CONTEXT_PATH,
            "--out",
            RECEIPT_PATH,
        ]
        try:
            created = await self.docker.run(create, timeout_s=120)
            if not created.ok:
                stderr = created.err_text().lower()
                return fail(
                    "runner_image_missing"
                    if "no such image" in stderr or "not found" in stderr
                    else "executor_create_failed"
                )
            payload = build_tar(
                {
                    "plan.json": seg_plan.model_dump_json().encode("utf-8"),
                    "context.json": context.model_dump_json().encode("utf-8"),
                }
            )
            copied = await self.docker.run(["cp", "-", f"{name}:{IN_DIR}"], input_bytes=payload, timeout_s=120)
            if not copied.ok:
                return fail("executor_input_copy_failed")
            run = await self.docker.run(["start", "--attach", name], timeout_s=remaining_s + 30, max_output=256 * 1024)
            if run.timed_out:
                await self.docker.run(["kill", name], timeout_s=30)
                return fail("executor_timeout", timed_out=True)
            fetched = await self.docker.run(
                ["cp", f"{name}:{RECEIPT_PATH}", "-"], timeout_s=120, max_output=limits.max_output_bytes * 4 + 65536
            )
            if not fetched.ok:
                return fail("executor_receipt_missing")
            if fetched.stdout_truncated:
                return fail("executor_receipt_too_large")
            try:
                raw = read_single_file(fetched.stdout, max_bytes=limits.max_output_bytes * 4)
                part = ExecutionReceipt.model_validate_json(raw)
            except (ArchiveError, ValidationError, ValueError):
                return fail("executor_receipt_invalid")
            if part.run_id != context.run_id or part.runtime_id != record.runtime_id:
                return fail("executor_receipt_mismatch")
            return part
        finally:
            await self.docker.run(["rm", "--force", "--volumes", name], timeout_s=60)

    def _ui_actors(self, record: SandboxRecord, segment: Segment) -> tuple[dict[str, Any], list[str]]:
        """Browser ``actors`` map (synthetic credentials as extra HTTP headers) for the segment."""
        actors: dict[str, Any] = {}
        missing: list[str] = []
        for item in segment.items:
            actor = getattr(item.action, "actor", None)
            if not actor or actor in actors:
                continue
            cred = self.resolve_actor(record.runtime_id, actor)
            if cred is None:
                missing.append(f"actor_credentials_missing:{actor}")
                continue
            actors[actor] = {"extra_http_headers": dict(cred.headers), "http_credentials": None}
        return actors, sorted(set(missing))

    async def _ui_segment(
        self, record: SandboxRecord, segment: Segment, remaining_s: float, run_id: str, candidate_hash: str | None
    ) -> ExecutionReceipt:
        """Delegate UI items to the browser-runner container (guide §6 I/O contract).

        The container runs as uid 10001 on a read-only root filesystem with a private ``/tmp``
        tmpfs, gets ``--timeout-ms`` for its own deadline and exits ``0`` (clean) or ``2`` (result
        written with infrastructure errors); any other exit is an infrastructure failure.
        """
        started = utcnow()

        def unavailable(error: str, *, timed_out: bool = False) -> ExecutionReceipt:
            return self.ui_unavailable(
                record,
                segment,
                error,
                run_id=run_id,
                candidate_hash=candidate_hash,
                started=started,
                timed_out=timed_out,
            )

        if not await self._image_present(self.browser_image):
            return unavailable("browser_image_missing")
        name = self._container_name(record, "browser")
        doc = ui_plan_document(segment, self.http_base_urls(record))
        actors, missing_actors = self._ui_actors(record, segment)
        if actors:
            doc["actors"] = actors
        redacted = {
            **doc,
            "actors": {
                actor: {"extra_http_headers": dict.fromkeys(entry["extra_http_headers"], "[REDACTED]")}
                for actor, entry in actors.items()
            },
        }
        self._save_exchange(record, "ui-plan.json", json.dumps(redacted, indent=2).encode("utf-8"))
        timeout_ms = min(max(int(remaining_s * 1000), BROWSER_MIN_TIMEOUT_MS), BROWSER_MAX_TIMEOUT_MS)
        create = [
            "create",
            "--name",
            name,
            *self._executor_hardening(record),
            *self._label_args(record, ROLE_BROWSER),
            "--user",
            f"{EXECUTOR_UID}:{EXECUTOR_UID}",
            "--read-only",
            "--tmpfs",
            f"{CONTAINER_TMP}:rw,nosuid,size=512m",
            "--shm-size",
            f"{self.browser_shm_mib}m",
            "--volume",
            IN_DIR,
            "--volume",
            OUT_DIR,
            "--memory",
            f"{self.browser_memory_mib}m",
            "--memory-swap",
            f"{self.browser_memory_mib}m",
            "--pids-limit",
            "1024",
            "--stop-timeout",
            "5",
            self.browser_image,
            "--plan",
            UI_PLAN_PATH,
            "--out",
            UI_RESULT_PATH,
            "--timeout-ms",
            str(timeout_ms),
        ]
        try:
            created = await self.docker.run(create, timeout_s=120)
            if not created.ok:
                return unavailable("browser_create_failed")
            # Root-owned 0644 files: readable by the runner, never writable by it.
            payload = build_tar({"ui-plan.json": json.dumps(doc).encode("utf-8")}, uid=0, gid=0, mode=0o644)
            copied = await self.docker.run(["cp", "-", f"{name}:{IN_DIR}"], input_bytes=payload, timeout_s=120)
            if not copied.ok:
                return unavailable("browser_input_copy_failed")
            run = await self.docker.run(["start", "--attach", name], timeout_s=remaining_s + 30, max_output=256 * 1024)
            if run.timed_out:
                await self.docker.run(["kill", name], timeout_s=30)
                return unavailable("browser_timeout", timed_out=True)
            exit_code = run.returncode
            exit_errors = [] if exit_code in BROWSER_RESULT_EXIT_CODES else [f"browser_exit:{exit_code}"]
            fetched = await self.docker.run(
                ["cp", f"{name}:{OUT_DIR}", "-"], timeout_s=300, max_output=self.max_artifact_bytes + 1024 * 1024
            )
            if not fetched.ok:
                return unavailable(exit_errors[0] if exit_errors else "browser_output_missing")
            if fetched.stdout_truncated:
                return unavailable("browser_output_too_large")
            dest = sandbox_dir(self.home, record.runtime_id) / "artifacts" / name
            try:
                extract_regular_files(fetched.stdout, dest, max_total_bytes=self.max_artifact_bytes)
            except (ArchiveError, OSError):
                return unavailable("browser_output_invalid")
            result_file = dest / Path(UI_RESULT_PATH).name
            if not result_file.is_file():
                return unavailable(exit_errors[0] if exit_errors else "browser_result_missing")
            ui = parse_ui_result(result_file.read_bytes())
            if exit_code == BROWSER_EXIT_INFRA and not ui.errors:
                exit_errors.append(f"browser_exit:{exit_code}")
            refs, names, shot_errors = await self._store_screenshots(record, dest, ui.screenshots)
            observations = []
            for obs in ui.observations:
                if obs.screenshot_ref is not None:
                    obs = obs.model_copy(update={"screenshot_ref": names.get(obs.screenshot_ref)})
                observations.append(obs)
            return ExecutionReceipt(
                receipt_id=new_id(),
                run_id=run_id,
                runtime_id=record.runtime_id,
                candidate_hash=candidate_hash,
                started_at=started,
                finished_at=utcnow(),
                infra=InfraStatus(
                    browser_available=ui.browser_available,
                    runner_ok=ui.browser_available and ui.runner_ok and not exit_errors,
                    timed_out=ui.timed_out,
                    blocked_egress_attempts=ui.blocked_egress_attempts,
                    errors=[*missing_actors, *exit_errors, *ui.errors, *shot_errors],
                ),
                ui=observations,
                reached_actions=len({(o.phase, o.action_index) for o in observations}),
                total_actions=len(segment.items),
                truncated=ui.text_truncated,
                evidence_refs=refs,
            )
        finally:
            await self.docker.run(["rm", "--force", "--volumes", name], timeout_s=60)

    @staticmethod
    def _verify_screenshots(dest: Path, shots: list[dict[str, str]]) -> tuple[list[str], list[str]]:
        """Only screenshots whose bytes match their declared sha256 become evidence refs."""
        verified, errors = DockerRunner._verified_screenshots(dest, shots)
        return [f"sha256:{digest}" for _, digest, _ in verified], errors

    @staticmethod
    def _verified_screenshots(
        dest: Path, shots: list[dict[str, str]]
    ) -> tuple[list[tuple[str, str, bytes]], list[str]]:
        verified: list[tuple[str, str, bytes]] = []
        errors: list[str] = []
        root = dest.resolve()
        for shot in shots:
            rel = shot["path"]
            rel = rel[len(OUT_DIR) + 1 :] if rel.startswith(OUT_DIR + "/") else rel.lstrip("/")
            local = (root / rel).resolve()
            data = b""
            if root in local.parents and local.is_file():
                data = local.read_bytes()
            digest = hashlib.sha256(data).hexdigest() if data else ""
            if digest and digest == shot["sha256"].removeprefix("sha256:"):
                verified.append((shot["name"], digest, data))
            else:
                errors.append("browser_screenshot_digest_mismatch")
        return verified, errors

    async def _store_screenshots(
        self, record: SandboxRecord, dest: Path, shots: list[dict[str, str]]
    ) -> tuple[list[str], dict[str, str], list[str]]:
        """Verified screenshots -> stored references (artifact sink, else ``sha256:<digest>``).

        Returns the evidence refs, the runner-local name -> ref map for ``screenshot_ref`` and
        errors. Unverified names map to nothing, so no observation points at unchecked bytes.
        """
        verified, errors = self._verified_screenshots(dest, shots)
        refs: list[str] = []
        names: dict[str, str] = {}
        for name, digest, data in verified:
            ref = f"sha256:{digest}"
            if self.artifact_sink is not None:
                try:
                    ref = await self.artifact_sink(record.project_id, name, data, SCREENSHOT_MEDIA_TYPE)
                except Exception:
                    errors.append("screenshot_store_failed")
            refs.append(ref)
            names[name] = ref
        return list(dict.fromkeys(refs)), names, errors

    # =========================================================================== logs
    async def collect_logs(self, runtime_id: str, *, max_bytes: int = 65536) -> dict[str, str]:
        """Bounded, redacted tail of every service's log (truncation is always marked)."""
        try:
            record = self._record(runtime_id)
        except Exception:
            return {}
        compose_path = self._compose_path(record)
        if not compose_path.is_file():
            return {}
        logs: dict[str, str] = {}
        for svc in record.manifest.services:
            res = await self.docker.compose(
                record.project_name,
                compose_path,
                ["logs", "--no-color", "--no-log-prefix", "--tail", "5000", svc.name],
                timeout_s=60,
                max_output=max(max_bytes * 8, 1024 * 1024),
            )
            text = tail_excerpt(res.stdout + res.stderr, max_bytes)
            if res.stdout_truncated or res.stderr_truncated:
                text = "[truncated: log output exceeded the collection buffer]\n" + text
            logs[svc.name] = self._redact(record, text)
        return logs

    # =========================================================================== cleanup
    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt:
        """Idempotent teardown: executor containers, ``compose down -v --remove-orphans``, labelled
        networks/volumes/images, local sandbox state (bounded logs and a tombstone are kept)."""
        started = time.monotonic()
        removed: list[str] = []
        errors: list[str] = []
        directory = sandbox_dir(self.home, runtime_id)
        try:
            record: SandboxRecord | None = self._record(runtime_id)
        except Exception:
            record = None
        if record is not None:
            record.status = SandboxState.CLEANING
            write_record(self.home, record)
        label = f"{LABEL_RUNTIME_ID}={runtime_id}"
        engine = await self.docker.run(["version", "--format", "{{.Server.Version}}"], timeout_s=30)
        if not engine.ok:
            errors.append("docker_engine_unreachable:manual_cleanup_required")
        else:
            containers = await self.docker.ids_by_label("container", label)
            if containers:
                res = await self.docker.run(["rm", "--force", "--volumes", *containers], timeout_s=120)
                if res.ok:
                    removed += [f"container:{c[:12]}" for c in containers]
                else:
                    errors.append("container_remove_failed")
            compose_path = directory / COMPOSE_FILE
            if compose_path.is_file():
                down = await self.docker.compose(
                    project_name(runtime_id),
                    compose_path,
                    ["down", "--volumes", "--remove-orphans", "--timeout", "5"],
                    timeout_s=180,
                )
                if not down.ok:
                    errors.append("compose_down_failed")
            for kind, args in (
                ("network", ["network", "rm"]),
                ("volume", ["volume", "rm", "--force"]),
                ("image", ["image", "rm", "--force"]),
            ):
                ids = await self.docker.ids_by_label(kind, label)
                if ids:
                    res = await self.docker.run([*args, *ids], timeout_s=180)
                    if res.ok:
                        removed += [f"{kind}:{i.removeprefix('sha256:')[:12]}" for i in ids]
            for kind in ("container", "network", "volume", "image"):
                leftover = await self.docker.ids_by_label(kind, label)
                if leftover:
                    errors.append(f"leftover_{kind}s:{len(leftover)}")
        if directory.exists():
            for child in directory.iterdir():
                if child.name in _PRESERVED_ON_CLEANUP:
                    continue
                try:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                except OSError:
                    errors.append(f"local_state_remove_failed:{child.name}")
            removed.append("sandbox_state")
        self._forget(runtime_id)
        receipt = CleanupReceipt(
            runtime_id=runtime_id,
            cleaned=not errors,
            removed=removed,
            errors=errors,
            duration_ms=int((time.monotonic() - started) * 1000),
            reason=reason,
        )
        if directory.exists() or record is not None:
            write_tombstone(
                directory,
                {
                    "runtime_id": runtime_id,
                    "reason": reason,
                    "cleaned": receipt.cleaned,
                    "errors": errors,
                    "at": datetime.now(UTC).isoformat(),
                    "status": (SandboxState.CLEANED if receipt.cleaned else SandboxState.CLEANUP_FAILED).value,
                },
            )
        return receipt

    async def _extend_expiry(self, record: SandboxRecord, expires_at: datetime) -> None:
        """Record a renewed expiry in a labelled lease marker volume (container, network and volume
        labels cannot change after creation). The reaper honours the latest marker of a runtime; older
        markers are removed, and cleanup removes the marker with the sandbox's other volumes."""
        name = f"{record.project_name}-lease-{epoch_seconds(expires_at)}"
        created = await self.docker.run(
            ["volume", "create", *self._label_args(record, ROLE_LEASE, expires_at=expires_at), name], timeout_s=60
        )
        if not created.ok:
            raise BackendUnavailableError(
                "could not record the renewed sandbox expiry",
                details={"runtime_id": record.runtime_id, "exit_code": created.returncode},
            )
        listed = await self.docker.run(
            [
                "volume",
                "ls",
                "-q",
                "--filter",
                f"label={LABEL_RUNTIME_ID}={record.runtime_id}",
                "--filter",
                f"label={LABEL_ROLE}={ROLE_LEASE}",
            ],
            timeout_s=30,
        )
        stale = [v.strip() for v in listed.text().splitlines() if v.strip() and v.strip() != name] if listed.ok else []
        if stale:
            await self.docker.run(["volume", "rm", "--force", *stale], timeout_s=60)

    async def _labelled_runtimes(self) -> dict[str, datetime]:
        """runtime_id -> effective expiry over every resource owned by this executor: the earliest
        ``expires_at`` of its resources, extended by its latest lease marker (renewed leases)."""
        found: dict[str, datetime] = {}
        renewed: dict[str, datetime] = {}

        def add(rid: str | None, exp: str | None, role: str | None = None) -> None:
            if rid and exp and exp.isdigit():
                moment = from_epoch_seconds(exp)
                if role == ROLE_LEASE:
                    renewed[rid] = max(renewed.get(rid, moment), moment)
                else:
                    found[rid] = min(found.get(rid, moment), moment)

        owner = f"{LABEL_EXECUTOR_ID}={self.executor_id}"
        fmt = (
            '{{.Label "'
            + LABEL_RUNTIME_ID
            + '"}}|{{.Label "'
            + LABEL_EXPIRES_AT
            + '"}}|{{.Label "'
            + LABEL_ROLE
            + '"}}'
        )
        for args in (
            ["ps", "--all", "--filter", f"label={owner}", "--format", fmt],
            ["network", "ls", "--filter", f"label={owner}", "--format", fmt],
            ["volume", "ls", "--filter", f"label={owner}", "--format", fmt],
        ):
            res = await self.docker.run(args, timeout_s=60)
            if res.ok:
                for line in res.text().splitlines():
                    rid, _, rest = line.strip().partition("|")
                    exp, _, role = rest.partition("|")
                    add(rid, exp, role)
        for image in await self.docker.ids_by_label("image", owner):
            labels = await self.docker.labels_of("image", image)
            add(labels.get(LABEL_RUNTIME_ID), labels.get(LABEL_EXPIRES_AT), labels.get(LABEL_ROLE))
        for rid, moment in renewed.items():
            found[rid] = max(found.get(rid, moment), moment)
        return found

    async def reap_expired(self, *, now: datetime | None = None) -> list[CleanupReceipt]:
        """Clean every sandbox of this executor whose ``org.bugclone.expires_at`` has passed (TH-14,
        NFR-13). Resources of other executors are never touched."""
        moment = now or utcnow()
        expired: set[str] = {rid for rid, exp in (await self._labelled_runtimes()).items() if exp <= moment}
        for record in list_records(self.home):
            if record.executor_id == self.executor_id and record.expires_at <= moment:
                expired.add(record.runtime_id)
        receipts = [await self.cleanup(rid, "ttl_expired") for rid in sorted(expired)]
        self._purge_tombstones(moment)
        return receipts

    def _purge_tombstones(self, moment: datetime) -> None:
        root = sandboxes_root(self.home)
        if not root.is_dir():
            return
        cutoff = moment - TOMBSTONE_RETENTION
        for entry in root.iterdir():
            tomb = entry / TOMBSTONE_FILE
            if entry.is_dir() and tomb.is_file() and not (entry / STATE_FILE).exists():
                if datetime.fromtimestamp(tomb.stat().st_mtime, tz=UTC) < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
