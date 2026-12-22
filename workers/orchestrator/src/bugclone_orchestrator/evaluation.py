# SPDX-License-Identifier: Apache-2.0
"""One oracle evaluation of one candidate dataset in a sandbox (Master §7.3-7.4, FR-21..FR-26).

reset database -> load fixture -> execute the compiled plan -> ``DefaultOracleEvaluator`` judges
the receipt. Infrastructure problems are never a match (T-11): they come back as INFRA_ERROR /
TIMEOUT outcomes from the runner and the oracle. A fixture that fails to load is an *invalid*
candidate, not a failure of the application. Each evaluation is an activity with a logical key, so
a resumed workflow never executes a recorded evaluation again (T-19).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from pydantic import BaseModel, Field

from bugclone_api.services import runs
from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.errors import BugCloneError, PolicyDeniedError, UnsupportedError, ValidationFailedError
from bugclone_domain.models.dataset import DatasetSchema, Fixture
from bugclone_domain.models.oracle import (
    CommandAction,
    CommandExitCheck,
    CommandJsonCheck,
    CompareCheck,
    HttpAction,
    HttpStatusCheck,
    JsonFieldCheck,
    NoMarkerCheck,
    OracleResult,
    OracleSpec,
    ReferenceSignature,
    UiAction,
    UiTextCheck,
    UiVisibleCheck,
    ValueRef,
)
from bugclone_domain.models.platform import CompositeBarrierReport
from bugclone_domain.protocols import ExecutionLimits
from bugclone_oracle import INFRA_OUTCOMES, is_strict_match
from bugclone_orchestrator.datasets import render_fixture_sql
from bugclone_orchestrator.logs import get_logger

log = get_logger("evaluation")
Verdict4 = Literal["matched", "not_matched", "invalid", "infra"]


class EvaluationRecord(BaseModel):
    """Activity receipt of one evaluation (no row values: load counts and the oracle result only)."""

    candidate_hash: str
    loaded: bool
    load_error: str | None = None
    row_counts: dict[str, int] = Field(default_factory=dict)
    result: OracleResult | None = None
    composite_barrier: CompositeBarrierReport | None = None  # FP-06: the restore before this evaluation
    fault_attempt: int | None = None  # FP-14: the fault-proxy attempt this evaluation ran in

    @property
    def classification(self) -> Verdict4:
        if not self.loaded:
            return "invalid"
        if self.result is None:
            return "infra"
        if self.result.outcome in INFRA_OUTCOMES:
            return "infra"
        return "matched" if is_strict_match(self.result) else "not_matched"

    @property
    def outcome(self) -> str:
        if not self.loaded:
            return "INVALID_FIXTURE"
        return str(self.result.outcome.value if self.result is not None else OracleOutcome.INFRA_ERROR.value)


class InfraAttemptFailed(Exception):
    """An evaluation ended in an infrastructure outcome; its activity is failed, not completed."""

    def __init__(self, record: EvaluationRecord) -> None:
        super().__init__(f"infrastructure outcome {record.outcome}")
        self.record = record


@dataclass
class EvaluationTarget:
    """What every evaluation of a run shares: sandbox, compiled oracle, schema reset script."""

    runtime_id: str
    spec: OracleSpec
    executable: ExecutablePlan
    schema_sql: str | None
    dataset_schema: DatasetSchema | None
    db_service: str | None
    limits: ExecutionLimits
    auth: Any | None = None  # bugclone_runner.auth.AuthDeclaration that issues synthetic bearer tokens
    event_plans: Mapping[str, Any] | None = None  # EventPlanBinding by plan id (capsule event scripts)
    # FP-06: restores a composite dataset behind the load barrier and starts the held services
    restore_state: Callable[[], Awaitable[CompositeBarrierReport]] | None = None
    # FP-14: services behind the oracle's approved fault proxies (OracleSpec.fault_proxies)
    fault_targets: tuple[str, ...] = ()


NEGATIVE_ORACLE_FILE = "oracle.json"  # tests/negative-control/oracle.json of a capsule
SEQUENCE_NEGATIVE_NOTE = "negative control: the recorded sequence replayed without its violating step"
DATA_NEGATIVE_NOTE = (
    "negative control: the failure persisted without the violating step (it is caused by the data), so the "
    "dataset negative control of the approved trigger decided"
)


def violation_without_trigger(spec: OracleSpec, control: OracleResult | None) -> bool:
    """Whether a sequence negative control still shows the reference failure: it completed with passing
    preconditions and every expected check the reference names failed again although the triggering
    actions were removed. The violation then does not need the recorded step; it is a property of the
    data (e.g. an API invariant probed on a stored record) and only a dataset control can refute it."""
    if control is None or not control.preconditions_pass or not control.infrastructure_ok:
        return False
    named = set(spec.reference_failure.failed_check_ids)
    failed = {a.id for a in control.assertions if a.phase == "expected" and not a.passed}
    return bool(named) and named <= failed


def sequence_negative_oracle(spec: OracleSpec) -> OracleSpec | None:
    """The negative control of an action-triggered oracle: the same setup, preconditions,
    observations and expected checks without the triggering ``actions`` phase (the discovery
    hand-off recipe "replay the sequence without the violating step"). It must PASS: the violation
    then needs the violating step and is not already present in the dataset or the setup.

    ``None`` when the oracle has no actions (the failure is a property of the data: a dataset
    negative control applies instead). Checks that need a removed request do not evaluate as a
    pass, so the control is conservative: it can only fail to confirm."""
    if not spec.actions:
        return None
    return spec.model_copy(update={"actions": [], "negative_control": None})


def pre_action_oracle(spec: OracleSpec) -> OracleSpec | None:
    """The oracle's checks that do not read what its actions produce, run without the actions.

    A synthesized dataset must not already fail these before the triggering action (a state the
    application never reaches). Checks that read an action's command output, HTTP response, saved
    variable or UI state are left out: without the actions they cannot pass, which says nothing
    about the dataset. ``None`` when the oracle has no actions or no check is left.
    """
    if not spec.actions:
        return None
    commands = {a.command for a in spec.actions if isinstance(a, CommandAction)}
    requests = {a.request for a in spec.actions if isinstance(a, HttpAction)}
    ui = any(isinstance(a, UiAction) for a in spec.actions)

    def reads_actions(ref: ValueRef) -> bool:
        if ref.source in ("response", "status"):
            return bool(ref.ref in requests)
        if ref.source == "command":
            return bool(ref.ref in commands)
        if ref.source == "ui":
            return ui
        return bool(ref.source == "var")

    def independent(check: Any) -> bool:
        if isinstance(check, CommandExitCheck | CommandJsonCheck):
            return bool(check.command not in commands)
        if isinstance(check, HttpStatusCheck | JsonFieldCheck):
            return bool(check.request not in requests)
        if isinstance(check, CompareCheck):
            return not (reads_actions(check.left) or reads_actions(check.right))
        if isinstance(check, UiVisibleCheck | UiTextCheck):
            return not ui
        if isinstance(check, NoMarkerCheck):
            return not (check.source == "response" and bool(check.request in requests))
        return True

    kept = [c for c in spec.expected if independent(c)]
    if not kept:
        return None
    return spec.model_copy(update={"actions": [], "expected": kept, "negative_control": None})


class Evaluator:
    def __init__(
        self,
        *,
        ctx: Any,
        run_id: str,
        runner: Any,
        target: EvaluationTarget,
        checkpoint: Callable[[], Awaitable[None]] | None = None,
        record: bool = True,
        fault_attempts: dict[str, int] | None = None,
    ) -> None:
        self.ctx = ctx
        self.run_id = run_id
        self.runner = runner
        self.target = target
        self.checkpoint = checkpoint
        self.record = record
        self.evaluations = 0
        # FP-14: logical evaluation key -> fault-proxy attempt (shared with sibling evaluators)
        self.fault_attempts: dict[str, int] = fault_attempts if fault_attempts is not None else {}

    def with_oracle(self, spec: OracleSpec, executable: ExecutablePlan) -> Evaluator:
        """A sibling evaluator in the same sandbox for another compiled oracle (negative controls)."""
        return Evaluator(
            ctx=self.ctx,
            run_id=self.run_id,
            runner=self.runner,
            target=replace(self.target, spec=spec, executable=executable),
            checkpoint=self.checkpoint,
            record=self.record,
            fault_attempts=self.fault_attempts,
        )

    async def prepare_database(
        self, fixture: Fixture | None, fixture_sql: str | None = None
    ) -> tuple[bool, str | None, dict[str, int]]:
        """Fresh schema, then the fixture (IR rendered by the datastore adapter, or capsule SQL).
        Returns ``(loaded, error_class, row_counts)``.

        Applications that declare synthetic bearer accounts get fresh tokens after every reset and
        load (a reset drops the application's token table): see :meth:`issue_tokens`."""
        t = self.target
        if t.db_service is None:
            return True, None, {}
        if t.schema_sql is not None:
            await self.runner.reset_database(t.runtime_id, schema_sql=t.schema_sql, service=t.db_service)
        if fixture_sql is not None:
            sql = fixture_sql
        elif fixture is None or fixture.row_count() == 0 or t.dataset_schema is None:
            return True, None, {}
        else:
            try:
                sql = render_fixture_sql(t.dataset_schema, fixture)
            except BugCloneError as exc:
                return False, f"render:{exc.code.value if exc.code else type(exc).__name__}", {}
        if not sql.strip() or all(line.strip().startswith("--") or not line.strip() for line in sql.splitlines()):
            return True, None, {}
        load = await self.runner.load_fixture_sql(t.runtime_id, sql, service=t.db_service)
        if not load.get("loaded"):
            return False, str(load.get("error_class") or load.get("sqlstate") or "load_failed"), {}
        return True, None, {str(k): int(v) for k, v in (load.get("row_counts") or {}).items()}

    async def issue_tokens(self) -> str | None:
        """Mint the synthetic accounts' tokens in the sandbox (trusted issue command of the app
        manifest). Returns an error class when issuance failed, else ``None``. Tokens stay in the
        runner's memory; they are never logged or stored.

        ``auth:refused:*`` means the command ran and refused (exit code or output), which is what a
        dataset without the synthetic accounts causes: the candidate is not loadable as a test state.
        Every other failure (timeout, the command could not start) is infrastructure."""
        auth = self.target.auth
        if auth is None or not getattr(auth, "issues_tokens", False):
            return None
        try:
            await self.runner.issue_actor_tokens(self.target.runtime_id, auth)
        except BugCloneError as exc:
            code = exc.code.value if exc.code else type(exc).__name__
            log.warning("synthetic token issuance failed", extra={"run_id": self.run_id, "error": code})
            return f"auth:refused:{code}" if isinstance(exc, ValidationFailedError) else f"auth:{code}"
        return None

    async def begin_fault_attempt(self) -> int | None:
        """FP-14: start a fresh attempt on the oracle's fault proxies (their per-attempt counters and seeded
        draws restart), so every evaluation sees the same declared faults. ``None`` when the oracle declares
        none. A backend without fault proxies, or a sandbox in which a declared proxy is not in place, is a
        typed UNSUPPORTED failure: the oracle is never evaluated without its approved faults."""
        targets = list(self.target.fault_targets)
        if not targets:
            return None
        begin = getattr(self.runner, "begin_fault_attempt", None)
        if begin is None:
            raise UnsupportedError(
                f"the oracle places FP-14 fault proxies, but the {type(self.runner).__name__} backend has none",
                details={
                    "services": targets,
                    "remediation": "run the case on the local Docker runner with the fault-proxy image "
                    "(just build-images)",
                },
            )
        answer = await begin(self.target.runtime_id, services=targets)
        placed = set((answer or {}).get("services") or [])
        missing = sorted(set(targets) - placed)
        attempt = (answer or {}).get("attempt")
        if missing or attempt is None:
            raise UnsupportedError(
                "the oracle's fault proxies are not in place in the sandbox",
                details={"missing": missing, "remediation": "check the fault-proxy image and the sandbox profile"},
            )
        return int(attempt)

    async def _execute(
        self,
        *,
        fixture: Fixture | None,
        fixture_sql: str | None,
        candidate_hash: str,
        reference: ReferenceSignature | None,
        run_index: int,
        negative: bool,
    ) -> EvaluationRecord:
        barrier: CompositeBarrierReport | None = None
        if self.target.restore_state is not None:
            # every store is restored before the application starts; a closed barrier raises (FP-06)
            barrier = await self.target.restore_state()
        loaded, error, counts = await self.prepare_database(fixture, fixture_sql)
        if not loaded:
            return EvaluationRecord(candidate_hash=candidate_hash, loaded=False, load_error=error)
        if barrier is not None:
            counts = {**counts, **{f"{r.store_id}.records": r.records for r in barrier.stores}}
        auth_error = await self.issue_tokens()
        if auth_error is not None and auth_error.startswith("auth:refused:"):
            # the dataset cannot serve the synthetic accounts (e.g. a reduction removed them)
            return EvaluationRecord(
                candidate_hash=candidate_hash, loaded=False, load_error=auth_error, row_counts=counts
            )
        if auth_error is not None:
            # no receipt: classified as an infrastructure outcome and retried, never a verdict
            return EvaluationRecord(
                candidate_hash=candidate_hash, loaded=True, load_error=auth_error, row_counts=counts
            )
        extra: dict[str, Any] = {"event_plans": dict(self.target.event_plans)} if self.target.event_plans else {}
        fault_attempt = await self.begin_fault_attempt()
        receipt = await self.runner.execute_plan(
            self.target.runtime_id,
            self.target.executable,
            run_id=self.run_id,
            candidate_hash=candidate_hash,
            limits=self.target.limits,
            **extra,
        )
        result = self.ctx.oracle.evaluate_sync(
            self.target.spec, receipt, reference, run_index=run_index, is_negative_control=negative
        )
        return EvaluationRecord(
            candidate_hash=candidate_hash,
            loaded=True,
            row_counts=counts,
            result=result,
            composite_barrier=barrier,
            fault_attempt=fault_attempt,
        )

    async def evaluate(
        self,
        *,
        key: str,
        fixture: Fixture | None,
        candidate_hash: str,
        reference: ReferenceSignature | None,
        run_index: int = 1,
        negative: bool = False,
        fixture_sql: str | None = None,
    ) -> EvaluationRecord:
        if self.checkpoint is not None:
            await self.checkpoint()

        async def run() -> EvaluationRecord:
            fresh = await self._execute(
                fixture=fixture,
                fixture_sql=fixture_sql,
                candidate_hash=candidate_hash,
                reference=reference,
                run_index=run_index,
                negative=negative,
            )
            if fresh.classification == "infra":
                # never stored as a completed receipt: a resumed or retried workflow runs it again
                raise InfraAttemptFailed(fresh)
            return fresh

        retries = max(0, int(getattr(self.ctx.config, "infra_retries", 0)))
        record: EvaluationRecord | None = None
        for attempt in range(retries + 1):
            try:
                done: EvaluationRecord = await self.ctx.activity(self.run_id, key, run, result_type=EvaluationRecord)
            except InfraAttemptFailed as failed:
                record = failed.record
                self.evaluations += 1
                await self._account(record, await self.infra_key(key, attempt + 1))
                log.warning(
                    "infrastructure failure during an evaluation",
                    extra={"run_id": self.run_id, "attempt": attempt + 1, "outcome": record.outcome},
                )
                if self.checkpoint is not None:
                    await self.checkpoint()
                continue
            self.evaluations += 1
            if done.fault_attempt is not None:
                self.fault_attempts[key] = done.fault_attempt
            await self._account(done, key[:300])
            return done
        assert record is not None
        return record

    async def infra_key(self, key: str, fallback_attempt: int) -> str:
        """Logical key of one failed *physical* attempt of evaluation ``key``.

        Every attempt of an activity gets the next attempt number of its ``(run, logical key)``, also
        across workflow retries (a ``RetryLater`` releases the run and the next claim replays the
        workflow). The infrastructure record of an attempt is therefore keyed by that number: a retried
        workflow records ``#infra4`` instead of a second, different ``#infra1`` (which the API refuses as
        an idempotency conflict). Without a recording database the loop counter is used."""
        number: int | None = None
        database = getattr(self.ctx, "database", None)
        if self.record and database is not None:
            from sqlalchemy import func, select

            from bugclone_api.db.models import Activity
            from bugclone_api.services.activities import run_scope

            async with database.session() as session:
                number = (
                    await session.execute(
                        select(func.max(Activity.attempt)).where(
                            Activity.scope == run_scope(self.run_id), Activity.logical_key == key
                        )
                    )
                ).scalar_one_or_none()
        return f"{key[:280]}#infra{int(number or fallback_attempt)}"

    async def _account(self, record: EvaluationRecord, logical_key: str) -> None:
        if record.result is None:
            return
        if record.result.outcome == OracleOutcome.POLICY_DENIED:
            raise PolicyDeniedError(
                "the oracle plan was denied by the sandbox policy", details={"key": logical_key[:120]}
            )
        self.ctx.metrics.oracle_run(record.result.outcome.value)
        if self.record:
            async with self.ctx.database.transaction() as session:
                await runs.record_oracle_run(session, self.run_id, record.result, logical_key=logical_key)
