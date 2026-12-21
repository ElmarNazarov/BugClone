# SPDX-License-Identifier: Apache-2.0
"""Safe OracleSpec compiler (Master stage 5: "DSL schemas and safe compiler").

Wraps :func:`bugclone_domain.compile.compile_executable_plan` (stable ``pre-N``/``rule-N`` ids,
reference validation, explicit setup/actions/observe phases) with the oracle-specific safety checks
that must hold before anything is executed:

* every ``SqlObservation.sql`` is a single read-only SELECT (:func:`validate_select`) whose
  ``%(name)s`` placeholders match ``params`` exactly;
* every regex used by a check (``ui_text.regex``, literal right operand of ``matches``) is accepted by
  the bounded regex policy;
* every non-literal ``ValueRef`` names its source object.
"""

from __future__ import annotations

from typing import Any

from bugclone_domain.compile import ExecutablePlan, compile_executable_plan
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.oracle import (
    Check,
    CommandJsonCheck,
    CompareCheck,
    OracleSpec,
    SqlValueCheck,
    UiTextCheck,
    ValueRef,
)
from bugclone_oracle.semantics import regex_rejection_reason
from bugclone_oracle.sqlguard import sql_parameter_names, tokenize, validate_select


def _check_regex(check_id: str | None, pattern: Any) -> None:
    reason = regex_rejection_reason(pattern) if isinstance(pattern, str) else "regex must be a string"
    if reason is not None:
        raise ValidationFailedError(f"check {check_id}: {reason}", details={"check_id": check_id})


def _check_ref(check_id: str | None, ref: ValueRef) -> None:
    if ref.source != "literal" and not ref.ref:
        raise ValidationFailedError(
            f"check {check_id}: {ref.source} value reference must name its source", details={"check_id": check_id}
        )


def _validate_check(check: Check) -> None:
    if isinstance(check, UiTextCheck) and check.regex is not None:
        _check_regex(check.id, check.regex)
    if isinstance(check, CompareCheck):
        _check_ref(check.id, check.left)
        _check_ref(check.id, check.right)
        if check.operator == "matches" and check.right.source == "literal":
            _check_regex(check.id, check.right.value)
    if isinstance(check, SqlValueCheck | CommandJsonCheck) and check.operator == "matches":
        _check_regex(check.id, check.value)


def validate_oracle_sql(spec: OracleSpec) -> dict[str, str]:
    """Validate every SQL observation; returns ``{name: normalized_sql}``. Raises ``PolicyDeniedError``."""
    normalized: dict[str, str] = {}
    for name in sorted(spec.sql_observations):
        observation = spec.sql_observations[name]
        try:
            normalized[name] = validate_select(observation.sql)
        except PolicyDeniedError as exc:
            exc.details.setdefault("sql_observation", name)
            raise
        if any(token.kind == "param" and token.text.startswith("$") for token in tokenize(observation.sql)):
            raise ValidationFailedError(
                f"sql observation {name!r}: use named %(name)s placeholders (params are a mapping)",
                details={"sql_observation": name},
            )
        placeholders = set(sql_parameter_names(observation.sql))
        if placeholders and any(
            token.kind in ("op", "string", "qident") and "%" in token.text.replace("%%", "")
            for token in tokenize(observation.sql)
        ):
            raise ValidationFailedError(
                f"sql observation {name!r}: with %(name)s placeholders a literal % must be written %%",
                details={"sql_observation": name},
            )
        declared = set(observation.params)
        if placeholders != declared:
            raise ValidationFailedError(
                f"sql observation {name!r}: %(name)s placeholders and params differ",
                details={
                    "sql_observation": name,
                    "missing_params": sorted(placeholders - declared),
                    "unused_params": sorted(declared - placeholders),
                },
            )
    return normalized


def compile_oracle(spec: OracleSpec) -> tuple[OracleSpec, ExecutablePlan]:
    """Compile and safety-check an oracle. Raises ``ValidationFailedError`` or ``PolicyDeniedError``."""
    compiled, plan = compile_executable_plan(spec)
    for check in [*compiled.preconditions, *compiled.expected]:
        _validate_check(check)
    validate_oracle_sql(compiled)
    return compiled, plan
