# SPDX-License-Identifier: Apache-2.0
"""DefaultOracleEvaluator - implements ``bugclone_domain.protocols.OracleEvaluator`` (FR-21, FR-24, NFR-22).

Outcome rules (Master §6.5, §7.1, §7.6), evaluated in order:

1. The oracle is compiled with the safety checks of :func:`compile_oracle`: a SQL guard denial is
   ``POLICY_DENIED``; an invalid spec (unknown references, duplicate ids, unsafe regex) is
   ``INCONCLUSIVE``. A reference whose ``signature_id`` does not hash its content is ``INCONCLUSIVE``.
2. Infrastructure: cancelled -> ``CANCELLED``; sandbox policy denial -> ``POLICY_DENIED``; any
   timeout (run, request, command, SQL) -> ``TIMEOUT``; runner/target/browser failure, runner errors,
   requests that did not complete, commands that did not start -> ``INFRA_ERROR``. A command that
   fails while its output reports a timeout is ``TIMEOUT`` unless the reference failure is itself a
   timeout. These outcomes carry no assertions and can never match (T-11).
3. The scenario must have reached every action and every UI step of ``setup``/``actions`` must have
   succeeded, otherwise ``INCONCLUSIVE`` (Master §7.6 item 3).
4. Preconditions (``pre-N``) plus implicit 5xx failures of ``setup`` requests: any failure or
   unresolved precondition -> ``INCONCLUSIVE`` with ``preconditions_pass=False`` (unless
   ``match.require_preconditions`` is false, in which case evaluation continues and
   ``preconditions_pass`` stays false).
5. Expected checks (``rule-N``) plus implicit 5xx failures of ``actions``/``observe`` requests not
   governed by an ``http_status`` check. No failure -> ``PASS`` (``INCONCLUSIVE`` if a check is
   unresolved). Failures -> the observed signature is compared with the reference signature
   (``signatures_match``) or, before a baseline exists, with the declared ``reference_failure``
   (``matches_declared``): match -> ``MATCHED_FAILURE`` (``INCONCLUSIVE`` if some expected check is
   unresolved), otherwise ``DIFFERENT_FAILURE``.

``AssertionResult.passed=False`` always means a violated rule; unresolved checks are listed in
``notes`` instead of ``assertions`` (Master §6.5).
"""

from __future__ import annotations

import re
from typing import Any, Final

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.oracle import (
    AssertionResult,
    ExecutionReceipt,
    FailureSignature,
    OracleResult,
    OracleSpec,
    ReferenceSignature,
)
from bugclone_oracle.compiler import compile_oracle
from bugclone_oracle.observations import ReceiptLookup
from bugclone_oracle.semantics import CheckResult, EvalContext, Scope, evaluate_check, server_error_checks
from bugclone_oracle.signature import derive_signature, matches_declared, signatures_match

INFRA_OUTCOMES: Final[frozenset[OracleOutcome]] = frozenset(
    {OracleOutcome.INFRA_ERROR, OracleOutcome.TIMEOUT, OracleOutcome.CANCELLED, OracleOutcome.POLICY_DENIED}
)
_PRECEDENCE: Final[tuple[OracleOutcome, ...]] = (
    OracleOutcome.CANCELLED,
    OracleOutcome.POLICY_DENIED,
    OracleOutcome.TIMEOUT,
    OracleOutcome.INFRA_ERROR,
)
_UI_INFRA_ERROR = re.compile(
    r"browser|has been closed|target closed|net::err_|econnrefused|connection refused|crash|disconnected",
    re.IGNORECASE,
)
_SAFE_LABEL = re.compile(r"[^A-Za-z0-9_.:\- ]")
TIMEOUT_TEXT: Final = re.compile(
    r"time[ds]?[ _-]?out|timeouterror|etimedout|deadline[ _-]exceeded|statement_timeout", re.IGNORECASE
)


def _label(error: str) -> str:
    return _SAFE_LABEL.sub("?", error)[:64]


def classify_error(error: str) -> OracleOutcome:
    """Map a runner error string to an infrastructure outcome (timeouts never count as a match)."""
    lowered = error.lower()
    if "timeout" in lowered or "timed out" in lowered or "timed_out" in lowered:
        return OracleOutcome.TIMEOUT
    if "policy" in lowered:
        return OracleOutcome.POLICY_DENIED
    if "cancel" in lowered:
        return OracleOutcome.CANCELLED
    return OracleOutcome.INFRA_ERROR


def timeout_is_symptom(spec: OracleSpec) -> bool:
    """Whether the declared reference failure itself is a timeout (then timeouts in output are evidence)."""
    reference = spec.reference_failure
    texts = [reference.predicate, reference.error_code or "", *reference.stable_markers]
    return any(TIMEOUT_TEXT.search(text) for text in texts)


def classify_infrastructure(
    receipt: ExecutionReceipt, plan: ExecutablePlan, *, timeout_symptom: bool = False
) -> tuple[OracleOutcome | None, list[str]]:
    """Return the infrastructure outcome of a receipt (``None`` when infrastructure was fine) and why.

    A command that exits non-zero while its output reports a timeout is classified ``TIMEOUT`` (T-11:
    a test command failing because of an unrelated timeout is not the bug) unless ``timeout_symptom``
    says the reference failure itself is a timeout.
    """
    found: list[tuple[OracleOutcome, str]] = []
    infra = receipt.infra
    if infra.cancelled:
        found.append((OracleOutcome.CANCELLED, "run was cancelled"))
    if infra.policy_denied:
        found.append((OracleOutcome.POLICY_DENIED, "sandbox policy denied an action"))
    if infra.timed_out:
        found.append((OracleOutcome.TIMEOUT, "execution timed out"))
    if not infra.runner_ok:
        found.append((OracleOutcome.INFRA_ERROR, "runner reported a failure"))
    if not infra.target_healthy:
        found.append((OracleOutcome.INFRA_ERROR, "target was not healthy (FR-14)"))
    if plan.has_ui and infra.browser_available is False:
        found.append((OracleOutcome.INFRA_ERROR, "browser was not available"))
    if infra.errors:
        found.append((OracleOutcome.INFRA_ERROR, f"runner reported {len(infra.errors)} infrastructure error(s)"))
    for obs in receipt.http:
        if obs.error:
            found.append(
                (classify_error(obs.error), f"request {obs.request!r} ({obs.phase}) failed: {_label(obs.error)}")
            )
    for command in receipt.commands:
        if command.timed_out:
            found.append((OracleOutcome.TIMEOUT, f"command {command.command!r} ({command.phase}) timed out"))
        elif command.exit_code is None:
            found.append((OracleOutcome.INFRA_ERROR, f"command {command.command!r} ({command.phase}) did not run"))
        elif (
            command.exit_code != 0
            and not timeout_symptom
            and TIMEOUT_TEXT.search(f"{command.stdout_excerpt}\n{command.stderr_excerpt}")
        ):
            found.append(
                (
                    OracleOutcome.TIMEOUT,
                    f"command {command.command!r} ({command.phase}) exited {command.exit_code} after a timeout "
                    "unrelated to the reference failure",
                )
            )
    for sql in receipt.sql:
        if sql.error:
            found.append((classify_error(sql.error), f"SQL observation {sql.name!r} ({sql.phase}) failed"))
    for ui in receipt.ui:
        if not ui.ok and ui.error and _UI_INFRA_ERROR.search(ui.error):
            found.append((OracleOutcome.INFRA_ERROR, f"browser failure at UI step {ui.phase}[{ui.action_index}]"))
    if not found:
        return None, []
    outcome = min((o for o, _ in found), key=_PRECEDENCE.index)
    return outcome, [message for _, message in found]


def _assertion(result: CheckResult, phase: str) -> AssertionResult:
    return AssertionResult(
        id=result.check_id,
        phase="precondition" if phase == "precondition" else "expected",
        passed=result.status == "passed",
        expected=result.expected,
        actual=result.actual,
        message=result.message,
        evidence_id=result.evidence,
    )


class DefaultOracleEvaluator:
    """Deterministic oracle evaluation over an execution receipt. The LLM is never the judge."""

    async def evaluate(
        self,
        spec: OracleSpec,
        receipt: ExecutionReceipt,
        reference: ReferenceSignature | None,
        *,
        run_index: int = 1,
        is_negative_control: bool = False,
    ) -> OracleResult:
        return self.evaluate_sync(
            spec, receipt, reference, run_index=run_index, is_negative_control=is_negative_control
        )

    def evaluate_sync(
        self,
        spec: OracleSpec,
        receipt: ExecutionReceipt,
        reference: ReferenceSignature | None,
        *,
        run_index: int = 1,
        is_negative_control: bool = False,
    ) -> OracleResult:
        notes: list[str] = []
        evidence: list[str] = list(dict.fromkeys(receipt.evidence_refs))
        duration_ms = max(0, int((receipt.finished_at - receipt.started_at).total_seconds() * 1000))

        def result(outcome: OracleOutcome, **fields: Any) -> OracleResult:
            return OracleResult(
                run_id=receipt.run_id,
                candidate_hash=receipt.candidate_hash,
                run_index=run_index,
                outcome=outcome,
                reference_signature_id=reference.signature_id if reference is not None else None,
                duration_ms=duration_ms,
                evidence_refs=evidence,
                notes=notes,
                is_negative_control=is_negative_control,
                **fields,
            )

        try:
            compiled, plan = compile_oracle(spec)
        except PolicyDeniedError as exc:
            notes.append(f"oracle rejected by the SQL guard: {exc.message}")
            return result(OracleOutcome.POLICY_DENIED)
        except ValidationFailedError as exc:
            notes.append(f"oracle spec is invalid: {exc.message}")
            return result(OracleOutcome.INCONCLUSIVE)

        if reference is not None and reference.signature.signature_id() != reference.signature_id:
            notes.append("reference signature_id does not match its signature content; reference rejected")
            return result(OracleOutcome.INCONCLUSIVE)

        infra_outcome, infra_notes = classify_infrastructure(
            receipt, plan, timeout_symptom=timeout_is_symptom(compiled)
        )
        if infra_outcome is not None:
            notes.extend(infra_notes)
            return result(infra_outcome, infrastructure_ok=False)
        if receipt.infra.blocked_egress_attempts:
            notes.append(f"target attempted {receipt.infra.blocked_egress_attempts} blocked egress connection(s)")
        if receipt.truncated:
            notes.append("receipt was truncated by the collector; only retained observations were evaluated")

        if receipt.total_actions > 0 and receipt.reached_actions < receipt.total_actions:
            notes.append(
                f"scenario reached {receipt.reached_actions}/{receipt.total_actions} actions; "
                "the target action was not reached"
            )
            return result(OracleOutcome.INCONCLUSIVE)
        failed_steps = [u for u in receipt.ui if u.phase in ("setup", "actions") and not u.ok]
        if failed_steps:
            for step in failed_steps:
                notes.append(
                    f"UI step {step.phase}[{step.action_index}].steps[{step.step_index}] ({step.action}) failed; "
                    "the scenario did not reach the target state"
                )
            return result(OracleOutcome.INCONCLUSIVE)

        lookup = ReceiptLookup(receipt, plan)
        ctx = EvalContext(
            patterns=tuple(compiled.normalization.patterns),
            dynamic_fields=tuple(compiled.normalization.dynamic_fields),
        )

        def evaluate(checks: list[dict[str, Any]], scope: Scope) -> list[CheckResult]:
            return [
                *(evaluate_check(check, lookup, scope, ctx) for check in checks),
                *server_error_checks(checks, lookup, scope),
            ]

        pre_checks = [c.model_dump(mode="json") for c in compiled.preconditions]
        pre_results = evaluate(pre_checks, "precondition")
        assertions = [_assertion(r, "precondition") for r in pre_results if r.status in ("passed", "failed")]
        for r in pre_results:
            if r.status not in ("passed", "failed"):
                notes.append(f"precondition {r.check_id} unresolved: {r.message}")
        preconditions_pass = all(r.status == "passed" for r in pre_results)
        evidence.extend(r.evidence for r in pre_results if r.evidence and r.evidence not in evidence)
        if not preconditions_pass:
            failed_pre = [r.check_id for r in pre_results if r.status != "passed"]
            notes.append(f"preconditions not satisfied: {', '.join(failed_pre)}")
            if compiled.match.require_preconditions:
                return result(
                    OracleOutcome.INCONCLUSIVE,
                    preconditions_pass=False,
                    assertions=assertions,
                    normalization_applied=sorted(ctx.applied),
                )

        exp_checks = [c.model_dump(mode="json") for c in compiled.expected]
        exp_results = evaluate(exp_checks, "expected")
        assertions += [_assertion(r, "expected") for r in exp_results if r.status in ("passed", "failed")]
        evidence.extend(r.evidence for r in exp_results if r.evidence and r.evidence not in evidence)
        unresolved = [r for r in exp_results if r.status not in ("passed", "failed")]
        for r in unresolved:
            notes.append(f"expected check {r.check_id} unresolved: {r.message}")
        failed = [a for a in assertions if a.phase == "expected" and not a.passed]

        observed: FailureSignature | None = None
        if not failed:
            outcome = OracleOutcome.INCONCLUSIVE if unresolved else OracleOutcome.PASS
        else:
            try:
                observed = derive_signature(compiled, receipt, failed)
            except ValidationFailedError as exc:
                notes.append(f"failure signature could not be derived: {exc.message}")
                return result(
                    OracleOutcome.INCONCLUSIVE,
                    preconditions_pass=preconditions_pass,
                    assertions=assertions,
                    normalization_applied=sorted(ctx.applied),
                )
            if reference is not None:
                matched, reasons = signatures_match(observed, reference.signature, compiled.match)
                target = "the reference signature"
            else:
                matched, reasons = matches_declared(observed, compiled)
                target = "the declared reference failure"
            notes.extend(reasons)
            if matched and not unresolved:
                outcome = OracleOutcome.MATCHED_FAILURE
                notes.append(f"failure signature matches {target}")
            elif matched:
                outcome = OracleOutcome.INCONCLUSIVE
                notes.append(f"failure signature matches {target} but some expected checks are unresolved")
            else:
                outcome = OracleOutcome.DIFFERENT_FAILURE
        return result(
            outcome,
            observed_signature=observed,
            preconditions_pass=preconditions_pass,
            assertions=assertions,
            normalization_applied=sorted(ctx.applied),
        )
