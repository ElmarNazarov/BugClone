# SPDX-License-Identifier: Apache-2.0
"""Failure signature identity (Master §6.4, §6.5, §7.6 items 1, 3, 4; FR-21, FR-22).

A :class:`FailureSignature` is derived only from the approved oracle and the observations of a run;
it never contains raw response values. Its identity is ``signature_id`` = ``sha256`` over the
canonical JSON of the normalized signature (sorted, de-duplicated markers and failed check ids).

Fields:

* ``kind`` - the declared ``reference_failure.category`` when every failed check is compatible with
  it, otherwise derived from the failed checks (``http_error`` > ``exception`` > ``command_failure``
  > ``ui_state`` > ``invariant_violation``);
* ``operation_id`` - the operation under test: the operation of the first failed check whose request
  was executed in the ``actions`` phase, else the last HTTP action of ``actions``, else the operation
  of the first failed check's request, else ``command:<id>`` / ``sql:<name>``. Operations come from
  the approved spec (``operation_id`` or ``METHOD /path/{template}``), never from the receipt;
* ``http_status`` / ``error_code`` - status and code-like error identifier of the first failed HTTP
  status check (explicit or implicit 5xx); volatile uuid/timestamp/hex parts of codes are masked;
* ``stable_markers`` - declared markers evidenced by the run: found verbatim in the failure evidence
  (responses, logs, command output, UI text of the expected scope), equal to a failed check id, or -
  for oracle-defined categories (invariant/contract/ui/visual/event) - bound to the declared failing
  checks having failed;
* ``failed_check_ids`` and ``predicate`` - the failed expected checks and their canonical text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Final, Literal

from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.oracle import (
    AssertionResult,
    Check,
    CommandExitCheck,
    CommandJsonCheck,
    CompareCheck,
    ExecutionReceipt,
    FailureSignature,
    HttpAction,
    HttpStatusCheck,
    JsonFieldCheck,
    MatchPolicy,
    NoMarkerCheck,
    OracleResult,
    OracleSpec,
    ReferenceSignature,
    SqlValueCheck,
)
from bugclone_oracle.observations import ReceiptLookup
from bugclone_oracle.semantics import (
    MAX_MARKER_CORPUS,
    SERVER_ERROR_PREFIX,
    TEXT_PATTERN_ORDER,
    canonical,
    describe_check,
    jsonpath_find,
    mask_text,
)

CATEGORY_COMPATIBLE: Final[dict[str, frozenset[str]]] = {
    "invariant_violation": frozenset({"compare", "json_field", "sql_value", "command_json"}),
    "contract_violation": frozenset({"json_field", "http_status", "compare"}),
    "http_error": frozenset({"http_status", "server_error", "json_field", "no_marker"}),
    "exception": frozenset({"no_marker", "http_status", "server_error", "json_field"}),
    "ui_state": frozenset({"ui_visible", "ui_text"}),
    "visual": frozenset({"ui_visible", "ui_text"}),
    "command_failure": frozenset({"command_exit", "command_json", "no_marker"}),
    "event_order": frozenset({"compare", "sql_value", "command_json", "json_field"}),
}
ORACLE_DEFINED_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"invariant_violation", "contract_violation", "ui_state", "visual", "event_order"}
)
_DERIVED_KIND_PRIORITY: Final[tuple[tuple[str, str], ...]] = (
    ("server_error", "http_error"),
    ("http_status", "http_error"),
    ("no_marker", "exception"),
    ("command_exit", "command_failure"),
    ("command_json", "command_failure"),
    ("ui_visible", "ui_state"),
    ("ui_text", "ui_state"),
)
ReferenceProvenance = Literal["baseline", "discovery_episode", "declared", "capsule"]
REFERENCE_PROVENANCES: Final[tuple[ReferenceProvenance, ...]] = ("baseline", "discovery_episode", "declared", "capsule")
_ERROR_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:\-]{1,63}$")
_ERROR_CODE_PATHS: Final[tuple[str, ...]] = (
    "$.error.code",
    "$.error_code",
    "$.errorCode",
    "$.code",
    "$.error",
    "$.detail.code",
    "$.errors[0].code",
    "$.detail",
)


# ------------------------------------------------------------------------------------------ helpers
def operation_of(spec: OracleSpec, request: str) -> str | None:
    """Operation identity of a request from the approved spec (never from the untrusted receipt)."""
    req = spec.requests.get(request)
    if req is None:
        return None
    return req.operation_id or f"{req.method} {req.path}"


def inferred_operation(spec: OracleSpec) -> str | None:
    """The operation under test: the last HTTP action of the ``actions`` phase."""
    for action in reversed(spec.actions):
        if isinstance(action, HttpAction):
            return operation_of(spec, action.request)
    return None


def check_requests(check: Check | None) -> list[str]:
    if isinstance(check, HttpStatusCheck | JsonFieldCheck):
        return [check.request]
    if isinstance(check, CompareCheck):
        return [r.ref for r in (check.left, check.right) if r.source in ("response", "status") and r.ref]
    if isinstance(check, NoMarkerCheck) and check.source == "response" and check.request:
        return [check.request]
    return []


def extract_error_code(body: Any) -> str | None:
    """Code-like error identifier from a JSON error body (``TOTAL_OVERFLOW``, ``not_found`` ...)."""
    if body is None:
        return None
    for path in _ERROR_CODE_PATHS:
        found, value = jsonpath_find(body, path)
        if found and isinstance(value, str) and _ERROR_CODE.match(value):
            return mask_text(value, TEXT_PATTERN_ORDER, set())
    return None


def _check_kind(check_id: str, check: Check | None) -> str:
    if check_id.startswith(SERVER_ERROR_PREFIX):
        return "server_error"
    return check.kind if check is not None else "unknown"


def signature_kind(category: str, check_kinds: Iterable[str]) -> str:
    kinds = set(check_kinds)
    if kinds and kinds <= CATEGORY_COMPATIBLE.get(category, frozenset()):
        return category
    for check_kind, derived in _DERIVED_KIND_PRIORITY:
        if check_kind in kinds:
            return derived
    return "invariant_violation"


def _requests_of(check_id: str, check: Check | None) -> list[str]:
    if check_id.startswith(SERVER_ERROR_PREFIX):
        return [check_id[len(SERVER_ERROR_PREFIX) :]]
    return check_requests(check)


def _failure_operation(spec: OracleSpec, lookup: ReceiptLookup, ordered: list[tuple[str, Check | None]]) -> str | None:
    for check_id, check in ordered:
        for request in _requests_of(check_id, check):
            obs = lookup.latest_http(request, "expected")
            if obs is not None and obs.phase == "actions":
                operation = operation_of(spec, request)
                if operation is not None:
                    return operation
    inferred = inferred_operation(spec)
    if inferred is not None:
        return inferred
    for check_id, check in ordered:
        for request in _requests_of(check_id, check):
            operation = operation_of(spec, request)
            if operation is not None:
                return operation
    for _, check in ordered:
        if isinstance(check, CommandExitCheck | CommandJsonCheck):
            return f"command:{check.command}"
    for _, check in ordered:
        if isinstance(check, SqlValueCheck):
            return f"sql:{check.observation}"
        if isinstance(check, CompareCheck):
            for ref in (check.left, check.right):
                if ref.source == "sql" and ref.ref:
                    return f"sql:{ref.ref}"
    return None


def _failure_http(lookup: ReceiptLookup, ordered: list[tuple[str, Check | None]]) -> tuple[int | None, str | None]:
    for check_id, check in ordered:
        if check_id.startswith(SERVER_ERROR_PREFIX):
            request = check_id[len(SERVER_ERROR_PREFIX) :]
        elif isinstance(check, HttpStatusCheck):
            request = check.request
        else:
            continue
        obs = lookup.latest_http(request, "expected")
        if obs is None or obs.status is None:
            continue
        return obs.status, extract_error_code(obs.json_body)
    return None, None


def _evidence_corpus(receipt: ExecutionReceipt, lookup: ReceiptLookup) -> list[str]:
    texts: list[str] = []
    for obs in lookup.http_observations("expected"):
        body = "" if obs.json_body is None else canonical(obs.json_body)
        texts.append((obs.text_excerpt or "") + body)
    for command in receipt.commands:
        if command.phase in ("actions", "observe"):
            body = "" if command.json_body is None else canonical(command.json_body)
            texts.append(command.stdout_excerpt + command.stderr_excerpt + body)
    texts.extend(u.text for u in receipt.ui if u.phase in ("actions", "observe") and u.text)
    texts.extend(receipt.logs_excerpt.values())
    return [text[:MAX_MARKER_CORPUS] for text in texts]


def _observed_markers(
    spec: OracleSpec, receipt: ExecutionReceipt, lookup: ReceiptLookup, failed_ids: list[str]
) -> list[str]:
    reference = spec.reference_failure
    if not reference.stable_markers:
        return []
    bound = False
    if reference.category in ORACLE_DEFINED_CATEGORIES:
        if reference.failed_check_ids:
            bound = set(reference.failed_check_ids) <= set(failed_ids)
        else:
            bound = any(not cid.startswith(SERVER_ERROR_PREFIX) for cid in failed_ids)
    corpus = _evidence_corpus(receipt, lookup)
    observed = {
        marker
        for marker in reference.stable_markers
        if bound or marker in failed_ids or any(marker in text for text in corpus)
    }
    return sorted(observed)


def _predicate(ordered: list[tuple[str, Check | None]]) -> str:
    parts = []
    for check_id, check in ordered:
        if check_id.startswith(SERVER_ERROR_PREFIX):
            text = f"status({check_id[len(SERVER_ERROR_PREFIX) :]}) < 500"
        else:
            text = describe_check(check.model_dump(mode="json")) if check is not None else "unknown check"
        parts.append(f"{check_id}: {text}")
    return " AND ".join(parts)


# ------------------------------------------------------------------------------------------ public API
def derive_signature(spec: OracleSpec, receipt: ExecutionReceipt, failed: list[AssertionResult]) -> FailureSignature:
    """Derive the normalized failure signature of a run from its failed expected assertions."""
    compiled, plan = compile_executable_plan(spec)
    lookup = ReceiptLookup(receipt, plan)
    expected = {check.id: check for check in compiled.expected if check.id is not None}
    order = {check_id: index for index, check_id in enumerate(expected)}
    failed_ids = {a.id for a in failed if not a.passed and a.phase == "expected"}
    if not failed_ids:
        raise ValidationFailedError("derive_signature needs at least one failed expected assertion")
    unknown = sorted(i for i in failed_ids if i not in expected and not i.startswith(SERVER_ERROR_PREFIX))
    if unknown:
        raise ValidationFailedError(
            "failed assertions reference checks that are not in the oracle", details={"ids": unknown}
        )
    ordered_ids = sorted(failed_ids, key=lambda i: (0, order[i], "") if i in order else (1, 0, i))
    ordered: list[tuple[str, Check | None]] = [(i, expected.get(i)) for i in ordered_ids]
    status, error_code = _failure_http(lookup, ordered)
    signature = FailureSignature(
        kind=signature_kind(compiled.reference_failure.category, (_check_kind(i, c) for i, c in ordered)),
        operation_id=_failure_operation(compiled, lookup, ordered),
        stable_markers=_observed_markers(compiled, receipt, lookup, ordered_ids),
        failed_check_ids=ordered_ids,
        http_status=status,
        predicate=_predicate(ordered),
        error_code=error_code,
    )
    return signature.normalized()


def declared_signature(spec: OracleSpec) -> FailureSignature:
    """The human-declared ``reference_failure`` as a (partial) signature; used before a baseline exists."""
    reference = spec.reference_failure
    return FailureSignature(
        kind=reference.category,
        operation_id=reference.operation_id or inferred_operation(spec),
        stable_markers=list(reference.stable_markers),
        failed_check_ids=list(reference.failed_check_ids),
        http_status=reference.http_status,
        predicate=None,
        error_code=reference.error_code,
    ).normalized()


def _identity_gaps(reference: FailureSignature, policy: MatchPolicy, *, declared: bool) -> list[str]:
    """Master §6.4: a status code without operation + stable identifier/predicate is not an identity."""
    anchor = bool(
        (policy.require_same_operation and reference.operation_id)
        or (policy.require_same_predicate and reference.failed_check_ids)
    )
    identifier = bool(
        (policy.require_stable_markers and reference.stable_markers)
        or reference.error_code
        or (policy.require_same_predicate and (reference.failed_check_ids or reference.predicate))
        or (declared and policy.require_same_predicate and reference.kind in ORACLE_DEFINED_CATEGORIES)
    )
    gaps = []
    if not anchor:
        gaps.append("insufficient identity: the reference has no operation and no failed check ids to compare")
    if not identifier:
        gaps.append(
            "insufficient identity: the reference has no stable marker, error code or predicate to compare "
            "(an HTTP status alone is not a failure identity)"
        )
    return gaps


def _compare(observed: FailureSignature, reference: FailureSignature, policy: MatchPolicy) -> list[str]:
    reasons = []
    if observed.kind != reference.kind:
        reasons.append(f"kind differs: observed {observed.kind!r}, reference {reference.kind!r}")
    if (
        policy.require_same_operation
        and reference.operation_id is not None
        and observed.operation_id != reference.operation_id
    ):
        reasons.append(f"operation differs: observed {observed.operation_id!r}, reference {reference.operation_id!r}")
    if policy.require_same_predicate:
        if reference.failed_check_ids and observed.failed_check_ids != reference.failed_check_ids:
            reasons.append(
                f"failed checks differ: observed {observed.failed_check_ids}, reference {reference.failed_check_ids}"
            )
        if reference.predicate is not None and observed.predicate != reference.predicate:
            reasons.append("predicate differs from the reference predicate")
    if policy.require_stable_markers and observed.stable_markers != reference.stable_markers:
        reasons.append(
            f"stable markers differ: observed {observed.stable_markers}, reference {reference.stable_markers}"
        )
    if reference.http_status is not None and observed.http_status != reference.http_status:
        reasons.append(f"HTTP status differs: observed {observed.http_status}, reference {reference.http_status}")
    if reference.error_code is not None and observed.error_code != reference.error_code:
        reasons.append(f"error code differs: observed {observed.error_code!r}, reference {reference.error_code!r}")
    return reasons


def signatures_match(
    observed: FailureSignature, reference: FailureSignature, policy: MatchPolicy
) -> tuple[bool, list[str]]:
    """Compare an observed signature with a reference signature under ``policy``.

    Returns ``(matched, reasons)``; ``reasons`` lists every mismatch (empty when matched). A reference
    whose identity is insufficient (Master §6.4) never matches.
    """
    obs, ref = observed.normalized(), reference.normalized()
    reasons = _compare(obs, ref, policy) + _identity_gaps(ref, policy, declared=False)
    return not reasons, reasons


def matches_declared(observed: FailureSignature, spec: OracleSpec) -> tuple[bool, list[str]]:
    """Compare an observed signature with the declared ``reference_failure`` (no baseline yet)."""
    declared = declared_signature(spec)
    reasons = _compare(observed.normalized(), declared, spec.match) + _identity_gaps(
        declared, spec.match, declared=True
    )
    return not reasons, reasons


def reference_from_result(result: OracleResult, *, run_id: str, provenance: str) -> ReferenceSignature:
    """Freeze the observed signature of a MATCHED_FAILURE result as a reference (FR-22 baseline)."""
    checked = next((p for p in REFERENCE_PROVENANCES if p == provenance), None)
    if checked is None:
        raise ValidationFailedError(
            f"unknown reference provenance {provenance!r}", details={"allowed": list(REFERENCE_PROVENANCES)}
        )
    if result.outcome != OracleOutcome.MATCHED_FAILURE or result.observed_signature is None:
        raise ValidationFailedError(
            f"a reference signature requires a MATCHED_FAILURE result with an observed signature, got {result.outcome}"
        )
    if not result.preconditions_pass or not result.infrastructure_ok or result.is_negative_control:
        raise ValidationFailedError(
            "a reference signature requires passing preconditions, no infrastructure failure and a non-control run"
        )
    signature = result.observed_signature.normalized()
    return ReferenceSignature(
        signature=signature,
        signature_id=signature.signature_id(),
        provenance=checked,
        source_run_id=run_id,
        source_candidate_hash=result.candidate_hash,
        recorded_at=datetime.now(UTC),
    )
