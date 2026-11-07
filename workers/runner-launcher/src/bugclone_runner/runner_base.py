"""Backend-independent sandbox runner logic shared by the Docker and Kubernetes runners.

Subclasses provide the container primitives (run a runner-image segment, exec in a service, run a
browser segment, list running services, collect logs, pipe SQL into the database service); this
base implements plan execution (segments, ordering, variables, receipt merging), database
reset/load/introspection, leases and the sandbox state record.
"""

from __future__ import annotations

import asyncio
import json
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from bugclone_domain.compile import ExecutablePlan, compile_executable_plan
from bugclone_domain.enums import SandboxState
from bugclone_domain.errors import (
    BackendUnavailableError,
    ConflictError,
    PolicyDeniedError,
    UnsupportedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import LeaseToken, RuntimeRef, ServiceRole, ServiceSpec
from bugclone_domain.models.oracle import (
    ApprovedTestPlan,
    CommandAction,
    CommandObservation,
    ExecutionReceipt,
    InfraStatus,
    UiAction,
    UiObservation,
)
from bugclone_domain.protocols import ExecutionLimits
from bugclone_runner.context import EventPlanBinding, SandboxContext
from bugclone_runner.envs import (
    ActorCredentials,
    ActorCredentialSource,
    EnvValueSource,
    SyntheticEnv,
    is_postgres,
    load_or_create_key,
)
from bugclone_runner.postgres import (
    COUNTS_MARKER,
    INTROSPECTION_QUERY,
    JSON_MARKER,
    LOAD_PREAMBLE_LINES,
    OWN_TX_PREAMBLE_LINES,
    load_script,
    own_transaction_script,
    parse_marker_json,
    parse_psql_error,
    psql_argv,
    query_script,
    reset_script,
    row_counts_script,
)
from bugclone_runner.proc import ProcResult
from bugclone_runner.receipts import bound_receipt, excerpt, infra_error_receipt, merge_receipts, utcnow
from bugclone_runner.sandbox_state import (
    SandboxRecord,
    read_record,
    sandbox_dir,
    sandboxes_root,
    write_record,
)
from bugclone_runner.segments import Segment, plan_segments, sub_plan, total_actions
from bugclone_runner.sqltext import SqlTextError, has_transaction_control

SHELL_EXIT_CODES = (125, 126, 127)


class SandboxRunnerBase(ABC):
    """Shared implementation; see :class:`bugclone_runner.DockerRunner` for the local backend."""

    backend = "base"

    def __init__(
        self,
        *,
        home: Path,
        executor_id: str,
        env_values: EnvValueSource | None,
        actor_credentials: ActorCredentialSource | None,
        receipt_log_bytes: int,
    ) -> None:
        self.home = Path(home)
        self.executor_id = executor_id
        self.env = SyntheticEnv(load_or_create_key(sandboxes_root(self.home) / ".launcher.key"), env_values)
        self.actors = ActorCredentials(actor_credentials)
        self.receipt_log_bytes = receipt_log_bytes
        self._locks: dict[str, asyncio.Lock] = {}
        self._timeout_support: dict[tuple[str, str], bool] = {}

    # ------------------------------------------------------------------ primitives (backend specific)
    @abstractmethod
    async def _runner_segment(
        self,
        record: SandboxRecord,
        seg_plan: ExecutablePlan,
        context: SandboxContext,
        remaining_s: float,
        limits: ExecutionLimits,
    ) -> ExecutionReceipt: ...

    @abstractmethod
    async def _ui_segment(
        self, record: SandboxRecord, segment: Segment, remaining_s: float, run_id: str, candidate_hash: str | None
    ) -> ExecutionReceipt: ...

    @abstractmethod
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
    ) -> ProcResult: ...

    @abstractmethod
    async def _container_workdir(self, record: SandboxRecord, service: str) -> str: ...

    @abstractmethod
    async def _running_services(self, record: SandboxRecord) -> set[str]: ...

    @abstractmethod
    async def collect_logs(self, runtime_id: str, *, max_bytes: int = 65536) -> dict[str, str]: ...

    # ------------------------------------------------------------------ record helpers
    def _record(self, runtime_id: str) -> SandboxRecord:
        return read_record(self.home, runtime_id)

    def _lock(self, runtime_id: str) -> asyncio.Lock:
        return self._locks.setdefault(runtime_id, asyncio.Lock())

    def _forget(self, runtime_id: str) -> None:
        self._locks.pop(runtime_id, None)
        self._timeout_support = {k: v for k, v in self._timeout_support.items() if k[0] != runtime_id}

    def _redact(self, record: SandboxRecord, text: str) -> str:
        for value in self.env.all_injected_values(record.runtime_id, record.manifest):
            text = text.replace(value, "[REDACTED]")
        return text

    def _service(self, record: SandboxRecord, name: str) -> ServiceSpec:
        for svc in record.manifest.services:
            if svc.name == name:
                return svc
        raise ValidationFailedError(f"service {name!r} is not part of the sandbox")

    @staticmethod
    def _require_ready(record: SandboxRecord) -> None:
        if record.status is not SandboxState.READY:
            raise ConflictError("sandbox is not ready", details={"status": record.status.value})

    def _save_exchange(self, record: SandboxRecord, name: str, data: bytes) -> None:
        directory = sandbox_dir(self.home, record.runtime_id) / "exchange" / f"{record.exec_seq:04d}"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(data)

    def _next_seq(self, record: SandboxRecord) -> int:
        record.exec_seq += 1
        write_record(self.home, record)
        return record.exec_seq

    @staticmethod
    def http_base_urls(record: SandboxRecord) -> dict[str, str]:
        return {
            svc.name: f"http://{svc.name}:{svc.internal_port}"
            for svc in record.manifest.services
            if svc.internal_port and svc.role is not ServiceRole.TARGET_DATABASE
        }

    # ------------------------------------------------------------------ database
    async def _psql(
        self, record: SandboxRecord, service: str, script: str, *, single_transaction: bool, timeout_s: float
    ) -> ProcResult:
        svc = self._service(record, service)
        if not is_postgres(svc):
            raise UnsupportedError(f"service {service!r} is not a PostgreSQL database")
        ep = self.env.database_endpoint(record.runtime_id, record.manifest, svc)
        argv = psql_argv(user=ep.user, dbname=ep.dbname, single_transaction=single_transaction)
        result = await self._exec_service(
            record, service, argv, timeout_s=timeout_s, input_bytes=script.encode("utf-8"), max_output=64 * 1024 * 1024
        )
        if result.returncode in SHELL_EXIT_CODES and not result.stdout:
            raise BackendUnavailableError("database container is not reachable", details={"service": service})
        return result

    async def reset_database(self, runtime_id: str, *, schema_sql: str, service: str = "db") -> None:
        """Drop all user schemas, recreate ``public`` and apply ``schema_sql`` in one transaction."""
        record = self._record(runtime_id)
        self._require_ready(record)
        try:
            script = reset_script(schema_sql)
        except SqlTextError as exc:
            raise ValidationFailedError(f"schema SQL rejected: {exc}") from exc
        async with self._lock(runtime_id):
            result = await self._psql(record, service, script, single_transaction=True, timeout_s=300)
        if result.timed_out:
            raise BackendUnavailableError("database reset timed out", details={"service": service})
        if not result.ok:
            err = parse_psql_error(result.err_text(4000))
            raise ValidationFailedError(
                "database reset failed",
                details={
                    "service": service,
                    "sqlstate": err.sqlstate,
                    "error_class": err.error_class,
                    "line": err.line,
                },
            )

    async def load_fixture_sql(
        self, runtime_id: str, fixture_sql: str, *, service: str = "db", timeout_s: float = 600.0
    ) -> dict[str, Any]:
        """Load a fixture with ``ON_ERROR_STOP``; constraint failures are a normal result.

        A plain INSERT script runs in one transaction with deferred constraints (psql
        ``--single-transaction``). A script that manages its own transaction - a rendered
        ``bugclone_datastores`` fixture or a reference ``seed.sql`` with ``BEGIN; ... COMMIT;`` and
        ``setval`` - runs as-is, never wrapped a second time.

        Returns ``{"loaded": bool, "row_counts": {...}, "total_rows", "duration_ms", "sqlstate",
        "error_class", "line", "own_transaction"}``; constraint failures are a normal result
        (invalid candidate), not an exception, and never include row values.
        """
        record = self._record(runtime_id)
        self._require_ready(record)
        own_tx = has_transaction_control(fixture_sql)
        try:
            script = own_transaction_script(fixture_sql) if own_tx else load_script(fixture_sql)
        except SqlTextError as exc:
            raise ValidationFailedError(f"fixture SQL rejected: {exc}") from exc
        started = time.monotonic()
        async with self._lock(runtime_id):
            result = await self._psql(record, service, script, single_transaction=not own_tx, timeout_s=timeout_s)
            counts_result = None
            if own_tx and result.ok:
                # Counted by a separate session so that a script leaving a transaction open is
                # never reported with rows that were rolled back.
                counts_result = await self._psql(
                    record, service, row_counts_script(), single_transaction=False, timeout_s=120
                )
        duration_ms = int((time.monotonic() - started) * 1000)
        base: dict[str, Any] = {
            "duration_ms": duration_ms,
            "sqlstate": None,
            "error_class": None,
            "line": None,
            "own_transaction": own_tx,
        }
        if result.timed_out:
            return {**base, "loaded": False, "error_class": "timeout"}
        if not result.ok:
            offset = OWN_TX_PREAMBLE_LINES if own_tx else LOAD_PREAMBLE_LINES
            err = parse_psql_error(result.err_text(4000), line_offset=offset)
            return {**base, "loaded": False, "error_class": err.error_class, "sqlstate": err.sqlstate, "line": err.line}
        counted = counts_result if counts_result is not None else result
        try:
            counts = parse_marker_json(counted.text(), COUNTS_MARKER) if counted.ok else {}
        except ValueError:
            counts = {}
        row_counts = {str(k): int(v) for k, v in (counts or {}).items()}
        return {**base, "loaded": True, "row_counts": row_counts, "total_rows": sum(row_counts.values())}

    async def introspect_postgres(
        self, runtime_id: str, *, service: str = "db", query: str | None = None
    ) -> list[dict[str, Any]]:
        """Catalog rows for ``bugclone_datastores``.

        Without ``query`` the built-in catalog query returns one object per catalog item with a
        ``kind`` of column | constraint | index | enum | sequence | trigger | extension. A datastore
        adapter may pass its own single read-only SELECT; its rows are returned as column dicts.
        """
        record = self._record(runtime_id)
        self._require_ready(record)
        try:
            script = query_script(query or INTROSPECTION_QUERY)
        except SqlTextError as exc:
            raise ValidationFailedError(f"introspection query rejected: {exc}") from exc
        async with self._lock(runtime_id):
            result = await self._psql(record, service, script, single_transaction=False, timeout_s=120)
        if not result.ok:
            err = parse_psql_error(result.err_text(4000))
            details = {"service": service, "sqlstate": err.sqlstate, "error_class": err.error_class}
            if err.sqlstate is not None and not result.timed_out:
                # The database rejected the query (syntax, permissions, read-only violation).
                raise ValidationFailedError("introspection query failed", details=details)
            raise BackendUnavailableError("database introspection failed", details=details)
        rows = parse_marker_json(result.text(), JSON_MARKER)
        if not isinstance(rows, list):
            raise BackendUnavailableError("database introspection returned an unexpected payload")
        if query is None:
            return [row["r"] for row in rows if isinstance(row, dict) and isinstance(row.get("r"), dict)]
        return [row for row in rows if isinstance(row, dict)]

    # ------------------------------------------------------------------ execution
    async def execute(self, runtime_id: str, plan: ApprovedTestPlan, limits: ExecutionLimits) -> ExecutionReceipt:
        """Compile the approved plan's oracle and execute it (plan must match the running AppSpec)."""
        record = self._record(runtime_id)
        expected = plan.plan.app_spec_hash
        if expected is not None and expected != record.manifest.app_spec_hash:
            raise PolicyDeniedError(
                "test plan was approved for a different AppSpec than the one running in this sandbox",
                details={"runtime_id": runtime_id},
            )
        _, executable = compile_executable_plan(plan.plan.oracle)
        return await self.execute_plan(runtime_id, executable, run_id=record.run_id, candidate_hash=None, limits=limits)

    def _context(
        self,
        record: SandboxRecord,
        plan: ExecutablePlan,
        *,
        run_id: str,
        candidate_hash: str | None,
        variables: Mapping[str, Any],
        timeout_ms: int,
        limits: ExecutionLimits,
        bodies: Mapping[str, Any] | None,
        event_plans: Mapping[str, EventPlanBinding] | None,
    ) -> SandboxContext:
        m = record.manifest
        databases = {
            svc.name: self.env.database_endpoint(record.runtime_id, m, svc) for svc in m.services if is_postgres(svc)
        }
        actors = {}
        for actor in sorted({spec.actor for spec in plan.requests.values() if spec.actor}):
            cred = self.actors.resolve(record.runtime_id, actor)
            if cred is not None:
                actors[actor] = cred
        return SandboxContext(
            run_id=run_id,
            runtime_id=record.runtime_id,
            candidate_hash=candidate_hash,
            base_urls=self.http_base_urls(record),
            databases=databases,
            actors=actors,
            bodies=dict(bodies or {}),
            event_plans=dict(event_plans or {}),
            variables=dict(variables),
            timeout_ms=max(1000, timeout_ms),
            max_output_bytes=limits.max_output_bytes,
        )

    async def execute_plan(
        self,
        runtime_id: str,
        plan: ExecutablePlan,
        *,
        run_id: str,
        candidate_hash: str | None,
        limits: ExecutionLimits,
        bodies: Mapping[str, Any] | None = None,
        event_plans: Mapping[str, EventPlanBinding] | None = None,
    ) -> ExecutionReceipt:
        """Execute ``plan`` segment by segment and merge everything into one ExecutionReceipt.

        Never raises for sandbox-side problems: an unknown, unhealthy or expired sandbox yields an
        infrastructure-error receipt (FR-14: infra failures are never a reproduction).
        """
        started = utcnow()
        total = total_actions(plan)
        try:
            record = self._record(runtime_id)
        except Exception:
            return infra_error_receipt(
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                errors=["sandbox_not_found"],
                started_at=started,
                target_healthy=False,
                total_actions=total,
            )
        if record.status is not SandboxState.READY:
            return infra_error_receipt(
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                errors=[f"sandbox_not_ready:{record.status.value}"],
                started_at=started,
                target_healthy=False,
                total_actions=total,
            )
        if record.expires_at <= started:
            return infra_error_receipt(
                run_id=run_id,
                runtime_id=runtime_id,
                candidate_hash=candidate_hash,
                errors=["sandbox_expired"],
                started_at=started,
                total_actions=total,
            )
        deadline = time.monotonic() + limits.timeout_ms / 1000
        parts: list[ExecutionReceipt] = []
        extra: list[InfraStatus] = []
        variables: dict[str, Any] = {}
        async with self._lock(runtime_id):
            for segment in plan_segments(plan):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    extra.append(InfraStatus(timed_out=True, errors=["execution_timeout"]))
                    break
                if segment.kind == "runner":
                    seg_plan = sub_plan(plan, segment, variables)
                    context = self._context(
                        record,
                        seg_plan,
                        run_id=run_id,
                        candidate_hash=candidate_hash,
                        variables=variables,
                        timeout_ms=int(remaining * 1000),
                        limits=limits,
                        bodies=bodies,
                        event_plans=event_plans,
                    )
                    part = await self._runner_segment(record, seg_plan, context, remaining, limits)
                elif segment.kind == "command":
                    part = await self._command_segment(record, plan, segment, deadline, run_id, candidate_hash)
                else:
                    part = await self._ui_segment(record, segment, remaining, run_id, candidate_hash)
                parts.append(part)
                variables.update(part.variables)
                if part.infra.timed_out or part.infra.cancelled:
                    break
            running = await self._running_services(record)
            dead = [svc.name for svc in record.manifest.services if svc.name not in running]
            if dead:
                extra.append(InfraStatus(target_healthy=False, errors=[f"service_not_running:{n}" for n in dead]))
        logs = await self.collect_logs(runtime_id, max_bytes=self.receipt_log_bytes)
        receipt = merge_receipts(
            parts,
            run_id=run_id,
            runtime_id=runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=utcnow(),
            total_actions=total,
            extra_infra=extra,
            logs_excerpt=logs,
        )
        receipt.variables = {**plan.variables, **receipt.variables}
        receipt = bound_receipt(receipt, limits.max_output_bytes)
        self._save_exchange(record, "receipt.json", receipt.model_dump_json(indent=2).encode("utf-8"))
        return receipt

    async def _supports_timeout(self, record: SandboxRecord, service: str) -> bool:
        key = (record.runtime_id, service)
        if key not in self._timeout_support:
            res = await self._exec_service(record, service, ["timeout", "5", "true"], timeout_s=30)
            self._timeout_support[key] = res.ok
        return self._timeout_support[key]

    async def _command_segment(
        self,
        record: SandboxRecord,
        plan: ExecutablePlan,
        segment: Segment,
        deadline: float,
        run_id: str,
        candidate_hash: str | None,
    ) -> ExecutionReceipt:
        """Approved commands run inside their named service with a hard timeout (``timeout -s KILL``
        when the image provides it; otherwise the client is killed and the receipt says so)."""
        started = utcnow()
        infra = InfraStatus()
        observations: list[CommandObservation] = []
        reached = 0
        service_names = {s.name for s in record.manifest.services}
        for item in segment.items:
            action = item.action
            assert isinstance(action, CommandAction)
            cmd = plan.commands.get(action.command)
            if cmd is None or cmd.service not in service_names:
                infra.errors.append(f"unknown_command_or_service:{action.command}")
                observations.append(CommandObservation(phase=item.phase, command=action.command))
                reached += 1
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                infra.timed_out = True
                infra.errors.append("execution_timeout")
                break
            timeout_s = min(cmd.timeout_ms / 1000, remaining)
            workdir = None
            if cmd.cwd_relative not in ("", "."):
                base = await self._container_workdir(record, cmd.service)
                workdir = base.rstrip("/") + "/" + cmd.cwd_relative.replace("\\", "/")
            argv = list(cmd.argv)
            wrapped = await self._supports_timeout(record, cmd.service)
            if wrapped:
                argv = ["timeout", "-s", "KILL", str(max(1, int(timeout_s + 0.999))), *argv]
            res = await self._exec_service(record, cmd.service, argv, timeout_s=timeout_s + 15, workdir=workdir)
            timed_out = res.timed_out or (
                wrapped and res.returncode in (124, 137) and res.duration_ms >= timeout_s * 1000 * 0.95
            )
            if res.timed_out and not wrapped:
                infra.errors.append(f"command_may_still_run:{action.command}")
            stdout_text = res.stdout.decode("utf-8", errors="replace")
            json_body: Any = None
            if cmd.expects_json and not timed_out and not res.stdout_truncated:
                try:
                    json_body = json.loads(stdout_text)
                except ValueError:
                    json_body = None
            out_excerpt, _ = excerpt(self._redact(record, stdout_text), 4096)
            err_excerpt, _ = excerpt(self._redact(record, res.stderr.decode("utf-8", errors="replace")), 4096)
            observations.append(
                CommandObservation(
                    phase=item.phase,
                    command=action.command,
                    exit_code=None if timed_out else res.returncode,
                    stdout_excerpt=out_excerpt,
                    stderr_excerpt=err_excerpt,
                    json_body=json_body,
                    timed_out=timed_out,
                )
            )
            reached += 1
        return ExecutionReceipt(
            receipt_id=new_id(),
            run_id=run_id,
            runtime_id=record.runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=utcnow(),
            infra=infra,
            commands=observations,
            reached_actions=reached,
            total_actions=len(segment.items),
        )

    @staticmethod
    def ui_unavailable(
        record: SandboxRecord,
        segment: Segment,
        error: str,
        *,
        run_id: str,
        candidate_hash: str | None,
        started: Any,
        timed_out: bool = False,
    ) -> ExecutionReceipt:
        """Honest receipt for UI items that could not run (browser image or backend unavailable)."""
        obs = []
        for item in segment.items:
            assert isinstance(item.action, UiAction)
            obs.append(
                UiObservation(
                    phase=item.phase,
                    action_index=item.index,
                    step_index=0,
                    action=item.action.steps[0].action,
                    ok=False,
                    error=error,
                    browser=item.action.browser,
                )
            )
        return ExecutionReceipt(
            receipt_id=new_id(),
            run_id=run_id,
            runtime_id=record.runtime_id,
            candidate_hash=candidate_hash,
            started_at=started,
            finished_at=utcnow(),
            infra=InfraStatus(runner_ok=False, browser_available=False, errors=[error], timed_out=timed_out),
            ui=obs,
            reached_actions=0,
            total_actions=len(segment.items),
        )

    # ------------------------------------------------------------------ leases
    async def renew_lease(self, runtime_id: str, lease: LeaseToken) -> RuntimeRef:
        """Record a renewed lease (same lease id, later expiry) for a live sandbox."""
        record = self._record(runtime_id)
        if record.lease is not None and record.lease.lease_id != lease.lease_id:
            raise ConflictError("sandbox is leased by another holder", details={"runtime_id": runtime_id})
        record.lease = lease
        write_record(self.home, record)
        return self.runtime_ref(runtime_id)

    def runtime_ref(self, runtime_id: str) -> RuntimeRef:
        record = self._record(runtime_id)
        return RuntimeRef(
            runtime_id=record.runtime_id,
            run_id=record.run_id,
            status=record.status,
            network_name=record.network_name,
            endpoints=record.endpoints,
            expires_at=record.expires_at,
            resource_usage={"health": record.health},
            executor_id=self.executor_id,
        )
