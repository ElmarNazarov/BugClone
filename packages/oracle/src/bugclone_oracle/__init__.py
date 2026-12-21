# SPDX-License-Identifier: Apache-2.0
"""BugClone failure oracle: SQL guard, oracle evaluation, signature identity, verification gate,
fix verdict and capsule test renderers (Master §6.4, §6.5, §7.1, §7.6, §7.7; FR-19, FR-21-26).

The LLM is never the judge: verdicts come only from :func:`aggregate_verification` over results of
:class:`DefaultOracleEvaluator`, which evaluates approved, typed oracles against sandbox receipts.
"""

from bugclone_oracle.compiler import compile_oracle, validate_oracle_sql
from bugclone_oracle.evaluator import INFRA_OUTCOMES, DefaultOracleEvaluator, classify_error, classify_infrastructure
from bugclone_oracle.render import render_playwright, render_pytest
from bugclone_oracle.semantics import JsonPathError, JsonPathNotFound, jsonpath_find, jsonpath_get
from bugclone_oracle.signature import (
    declared_signature,
    derive_signature,
    matches_declared,
    reference_from_result,
    signatures_match,
)
from bugclone_oracle.sqlguard import is_read_only_select, sql_parameter_names, to_numeric_params, validate_select
from bugclone_oracle.verification import (
    aggregate_verification,
    explain_fix_verdict,
    fix_verdict,
    is_strict_match,
    negative_control_status,
)

__all__ = [
    "INFRA_OUTCOMES",
    "DefaultOracleEvaluator",
    "JsonPathError",
    "JsonPathNotFound",
    "aggregate_verification",
    "classify_error",
    "classify_infrastructure",
    "compile_oracle",
    "declared_signature",
    "derive_signature",
    "explain_fix_verdict",
    "fix_verdict",
    "is_read_only_select",
    "is_strict_match",
    "jsonpath_find",
    "jsonpath_get",
    "matches_declared",
    "negative_control_status",
    "reference_from_result",
    "render_playwright",
    "render_pytest",
    "signatures_match",
    "sql_parameter_names",
    "to_numeric_params",
    "validate_oracle_sql",
    "validate_select",
]
