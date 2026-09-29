"""BugClone failure oracle: SQL guard, oracle evaluation, signature identity, verification gate,
fix verdict and capsule test renderers (Master §6.4, §6.5, §7.1, §7.6, §7.7; FR-19, FR-21-26).

The LLM is never the judge: verdicts come only from :func:`aggregate_verification` over results of
:class:`DefaultOracleEvaluator`, which evaluates approved, typed oracles against sandbox receipts.
"""

from bugclone_oracle.compiler import compile_oracle, validate_oracle_sql
from bugclone_oracle.semantics import JsonPathError, JsonPathNotFound, jsonpath_find, jsonpath_get
from bugclone_oracle.sqlguard import is_read_only_select, sql_parameter_names, to_numeric_params, validate_select

__all__ = [
    "JsonPathError",
    "JsonPathNotFound",
    "compile_oracle",
    "is_read_only_select",
    "jsonpath_find",
    "jsonpath_get",
    "sql_parameter_names",
    "to_numeric_params",
    "validate_oracle_sql",
    "validate_select",
]
