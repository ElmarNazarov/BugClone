# SPDX-License-Identifier: Apache-2.0
"""``WorkerContext``: everything a workflow step or an outbox handler needs (INTERFACES §1).

``activity(run_id, logical_key, fn, scope=...)`` runs ``fn`` at most once per logical key, on the
durable receipts of ``bugclone_api.services.activities`` (unique per scope + key, T-19): run work
uses the run's scope (``run:<id>``, the run status gates new attempts); run-less work names the
aggregate it belongs to (``case:<id>``, ``capsule:<id>``, ``artifact:<id>``, ``finding:<id>``...).
A completed key returns the stored receipt without calling ``fn`` again. Only a caller that names
neither a run nor a scope (an out-of-tree plug-in written for the first worker) falls back to the
local receipt store under ``{home}/worker-receipts``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import TypeAdapter
from pydantic_core import to_jsonable_python

from bugclone_api.db.session import Database
from bugclone_api.ports import Ports, load_default_ports
from bugclone_api.services import activities
from bugclone_api.settings import Settings
from bugclone_domain.errors import BackendUnavailableError, ConflictError
from bugclone_oracle import DefaultOracleEvaluator
from bugclone_orchestrator.config import OrchestratorConfig
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.metrics import WorkerMetrics
from bugclone_orchestrator.signals import RunCancelled
from bugclone_privacy import redact_text

T = TypeVar("T")
log = get_logger("context")

RunnerFactory = Callable[[], Any]
EngineFactory = Callable[[], Any]


def default_executor_id() -> str:
    """Stable per host + home: a restarted worker resumes its own RUNNING activities (NFR-12)."""
    host = socket.gethostname().split(".")[0][:60] or "host"
    return f"worker-{host}".lower()


def encode_value(value: Any) -> Any:
    """JSON form of an activity result (pydantic models by alias, so they validate back)."""
    return to_jsonable_python(value, by_alias=True)


def decode_value(data: Any, result_type: Any | None) -> Any:
    if result_type is None:
        return data
    return TypeAdapter(result_type).validate_python(data)


def error_text(exc: BaseException) -> str:
    """Type name plus the redacted message (stored on activities and outbox messages)."""
    text = str(exc).strip()[:2000]
    if not text:
        return type(exc).__name__
    try:
        text = redact_text(text)
    except Exception:
        return type(exc).__name__
    return f"{type(exc).__name__}: {text}"[:900]


class ActivityInProgress(RuntimeError):
    """A run-less activity is still running on another worker whose lease is alive.

    Not a ``BugCloneError``: the outbox message is retried with backoff (never dead-lettered) and
    runs once the other attempt finished or its lease expired."""


class LocalReceiptStore:
    """Receipts of activities that name neither a run nor a scope (legacy plug-ins only)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, logical_key: str) -> Path:
        digest = hashlib.sha256(logical_key.encode("utf-8")).hexdigest()
        return self.root / digest[:2] / f"{digest}.json"

    def get(self, logical_key: str) -> tuple[bool, Any]:
        path = self._path(logical_key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False, None
        except (OSError, ValueError):
            return False, None
        if data.get("logical_key") != logical_key:
            return False, None
        return True, data.get("value")

    def put(self, logical_key: str, value: Any) -> None:
        path = self._path(logical_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        payload = {"logical_key": logical_key, "value": value, "completed_at": datetime.now(UTC).isoformat()}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)


def wire_bytes_scanner(ports: Ports) -> None:
    """Make sure ``ports.scan_bytes`` is the privacy leak gate (older API ports left it unset)."""
    if getattr(ports, "scan_bytes", None) is not None:
        return
    from bugclone_api import ports as api_ports

    factory = getattr(api_ports, "privacy_bytes_scanner", None)
    if factory is None:
        return
    try:
        import bugclone_privacy
    except ImportError:  # pragma: no cover - the workspace installs bugclone-privacy
        log.warning("bugclone_privacy is not installed: internal outputs are not secret-scanned")
        return
    ports.scan_bytes = factory(bugclone_privacy)


@dataclass
class WorkerContext:
    settings: Settings
    database: Database
    home: Path
    executor_id: str
    artifacts: Any
    oracle: DefaultOracleEvaluator
    runner_factory: RunnerFactory
    engine_factory: EngineFactory
    config: OrchestratorConfig = field(default_factory=OrchestratorConfig)
    metrics: WorkerMetrics = field(default_factory=WorkerMetrics)
    ports: Ports | None = None
    local_receipts: LocalReceiptStore | None = None
    #: ``(DeviceProfile, DeviceConfig) -> DeviceAdapter``; None selects the adapter of the profile's platform.
    device_adapter_factory: Callable[..., Any] | None = None
    _principal_id: str | None = field(default=None, init=False, repr=False)
    _runs: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.local_receipts is None:
            self.local_receipts = LocalReceiptStore(self.home / "worker-receipts")

    # ------------------------------------------------------------------ in-flight runs
    def register_run(self, run_id: str, handle: Any) -> None:
        self._runs[run_id] = handle

    def unregister_run(self, run_id: str) -> None:
        self._runs.pop(run_id, None)

    def signal_cancel(self, run_id: str) -> bool:
        """Cooperative cancellation of a run executing in this process (``run.cancel``)."""
        handle = self._runs.get(run_id)
        if handle is None:
            return False
        handle.cancel_event.set()
        return True

    @property
    def active_runs(self) -> list[str]:
        return sorted(self._runs)

    # ------------------------------------------------------------------ activities
    async def activity(
        self,
        run_id: str | None,
        logical_key: str,
        fn: Callable[[], Awaitable[T]],
        *,
        result_type: Any | None = None,
        activity_type: str | None = None,
        allow_terminal: bool = False,
        scope: str | None = None,
    ) -> T:
        """Run ``fn`` at most once per ``(run_id | scope, logical_key)``.

        With ``result_type`` the fresh and the replayed result are both validated into that type;
        without it both paths return the JSON form of the result, so callers never observe a
        difference between a first execution and a resumed one. A run-less attempt still running
        on another worker raises :class:`ActivityInProgress` (retried, never final).
        """
        if run_id is None and scope is None:
            return await self._local_activity(logical_key, fn, result_type)
        kind = (activity_type or logical_key.split(":", 1)[0])[:64]
        try:
            async with self.database.transaction() as session:
                start = await activities.begin(
                    session,
                    run_id=run_id,
                    scope=scope if run_id is None else None,
                    type=kind,
                    logical_key=logical_key,
                    worker_id=self.executor_id,
                    lease_seconds=self.config.activity_lease_s,
                    allow_terminal=allow_terminal,
                )
                activity_id = start.activity.id
                stored = start.receipt
        except ConflictError as exc:
            if run_id is not None:
                raise  # the run driver retries the run
            raise ActivityInProgress(f"activity {logical_key[:80]} is running on another worker") from exc
        if start.already_completed:
            return decode_value((stored or {}).get("value"), result_type)  # type: ignore[no-any-return]
        heartbeat = asyncio.create_task(self._activity_heartbeat(activity_id))
        try:
            value = await fn()
        except BaseException as exc:
            heartbeat.cancel()
            cancelled = isinstance(exc, (asyncio.CancelledError, RunCancelled))
            with contextlib.suppress(Exception):
                async with self.database.transaction() as session:
                    await activities.fail(session, activity_id, error=error_text(exc), cancelled=cancelled)
            raise
        finally:
            heartbeat.cancel()
        encoded = encode_value(value)
        async with self.database.transaction() as session:
            await activities.complete(session, activity_id, receipt={"value": encoded})
        return decode_value(encoded, result_type)  # type: ignore[no-any-return]

    async def _local_activity(self, logical_key: str, fn: Callable[[], Awaitable[T]], result_type: Any | None) -> T:
        store = self.local_receipts
        assert store is not None
        found, value = await asyncio.to_thread(store.get, logical_key)
        if found:
            return decode_value(value, result_type)  # type: ignore[no-any-return]
        result = await fn()
        encoded = encode_value(result)
        await asyncio.to_thread(store.put, logical_key, encoded)
        return decode_value(encoded, result_type)  # type: ignore[no-any-return]

    async def _activity_heartbeat(self, activity_id: str) -> None:
        interval = max(1.0, min(self.config.heartbeat_interval_s, self.config.activity_lease_s / 3))
        while True:
            await asyncio.sleep(interval)
            try:
                async with self.database.transaction() as session:
                    alive = await activities.heartbeat(
                        session, activity_id, worker_id=self.executor_id, lease_seconds=self.config.activity_lease_s
                    )
                if not alive:
                    return
            except Exception as exc:  # a missed heartbeat is retried; the lease is longer than the interval
                log.warning(
                    "activity heartbeat failed", extra={"activity_id": activity_id, "error": type(exc).__name__}
                )

    # ------------------------------------------------------------------ shared services
    def get_ports(self) -> Ports:
        """The API's ports for services the worker calls; internal outputs (capsules, reports) are
        secret-scanned in memory through ``scan_bytes`` (``privacy_bytes_scanner(bugclone_privacy)``)."""
        if self.ports is None:
            self.ports = load_default_ports(self.settings)
            if self.ports.store is None and self.artifacts is not None:
                self.ports.store = self.artifacts
            wire_bytes_scanner(self.ports)
        return self.ports

    async def service_principal_id(self) -> str:
        if self._principal_id is None:
            from bugclone_orchestrator.principal import ensure_service_principal

            async with self.database.transaction() as session:
                self._principal_id = await ensure_service_principal(session)
        return self._principal_id

    def runner(self) -> Any:
        return self.runner_factory()

    def engine(self) -> Any:
        return self.engine_factory()

    def device_adapter(self, profile: Any, config: Any) -> Any:
        """The device adapter for one run (FP-18..20): the injected factory, or the registry's choice."""
        if self.device_adapter_factory is not None:
            return self.device_adapter_factory(profile, config)
        from bugclone_orchestrator.device import default_adapter_factory

        return default_adapter_factory(profile, config)

    def device_builds_dir(self) -> Path:
        return Path(self.config.device_builds_dir) if self.config.device_builds_dir else self.home / "device-builds"


def build_context(
    settings: Settings | None = None,
    *,
    config: OrchestratorConfig | None = None,
    executor_id: str | None = None,
    database: Database | None = None,
    metrics: WorkerMetrics | None = None,
) -> WorkerContext:
    """Production wiring: settings from the environment, the configured artifact store, the
    Docker runner (memoized: it keeps per-sandbox locks) and the engine resolved from
    ``BUGCLONE_ENGINE_BIN`` / ``BUGCLONE_ENGINE_IMAGE`` / the repository build."""
    from bugclone_artifacts import make_store

    settings = settings or Settings()
    home = Path(settings.home)
    home.mkdir(parents=True, exist_ok=True)
    worker_id = executor_id or os.environ.get("BUGCLONE_WORKER_ID") or default_executor_id()
    cfg = config or OrchestratorConfig.from_env()
    db = database or Database(settings.resolved_database_url())
    store = make_store(settings)
    runner_holder: dict[str, Any] = {}

    def runner_factory() -> Any:
        if "runner" not in runner_holder:
            try:
                from bugclone_runner import DockerRunner
                from bugclone_runner.evidence import artifact_store_sink
            except ImportError as exc:  # pragma: no cover - workspace always installs it
                raise BackendUnavailableError(
                    "bugclone-runner is not installed", details={"remediation": "uv sync --all-packages"}
                ) from exc
            from bugclone_orchestrator.offline_build import FailFastOfflineDocker
            from bugclone_runner.routing import ProfileRouter, kubernetes_mode, kubernetes_runner_from_env

            def docker_runner() -> Any:
                # browser screenshots become stored project artifacts (``artifact:<id>`` evidence refs);
                # offline image builds fail fast instead of retrying downloads for minutes
                return DockerRunner(
                    home=home,
                    executor_id=worker_id,
                    runner_image=settings.runner_image,
                    browser_image=settings.browser_image,
                    artifact_sink=artifact_store_sink(store),
                    docker=FailFastOfflineDocker(),
                )

            if kubernetes_mode():
                # Helm worker in Kubernetes mode (FP-26): cluster and hardened sandboxes run as
                # namespaces on the execution cluster; local_trusted only on a configured runner host.
                kubernetes = kubernetes_runner_from_env(
                    home=home, runner_image=settings.runner_image, browser_image=settings.browser_image
                )
                docker = docker_runner() if os.environ.get("DOCKER_HOST") else None
                runner_holder["runner"] = ProfileRouter(docker=docker, kubernetes=kubernetes)
            else:
                runner_holder["runner"] = docker_runner()
        return runner_holder["runner"]

    def engine_factory() -> Any:
        from bugclone_engine import EngineClient
        from bugclone_engine.client import resolve_engine_command

        command = resolve_engine_command(settings.engine_bin)
        return EngineClient.from_command(command, timeout_s=180.0)

    return WorkerContext(
        settings=settings,
        database=db,
        home=home,
        executor_id=worker_id,
        artifacts=store,
        oracle=DefaultOracleEvaluator(),
        runner_factory=runner_factory,
        engine_factory=engine_factory,
        config=cfg,
        metrics=metrics or WorkerMetrics(),
    )
