"""BugClone analysis: deterministic planner, guarded LLM roles, code index and fix proposals (guide §6)."""

from __future__ import annotations

from bugclone_analysis.analyze import analyze_case, hypothesis_confidence
from bugclone_analysis.codeindex import CodeIndex, Route, Symbol, normalize_route
from bugclone_analysis.conventions import AppConventions, load_conventions
from bugclone_analysis.ddl import SchemaInfo, parse_ddl
from bugclone_analysis.evidence import build_evidence
from bugclone_analysis.fix import FixApplyCheck, FixProposal, git_apply_check, propose_fix, validate_diff
from bugclone_analysis.injection import detect_injection
from bugclone_analysis.mock_rules import MOCK_RULES
from bugclone_analysis.openapi import OpenApiIndex
from bugclone_analysis.planner import Overrides, PlanContext, PlannerOutcome, plan_case
from bugclone_analysis.predicates import parse_predicates
from bugclone_analysis.roles import (
    FIX_PROMPT,
    INVESTIGATOR_PROMPT,
    PLANNER_PROMPT,
    REVIEWER_PROMPT,
)

__all__ = [
    "FIX_PROMPT",
    "INVESTIGATOR_PROMPT",
    "MOCK_RULES",
    "PLANNER_PROMPT",
    "REVIEWER_PROMPT",
    "AppConventions",
    "CodeIndex",
    "FixApplyCheck",
    "FixProposal",
    "OpenApiIndex",
    "Overrides",
    "PlanContext",
    "PlannerOutcome",
    "Route",
    "SchemaInfo",
    "Symbol",
    "analyze_case",
    "build_evidence",
    "detect_injection",
    "git_apply_check",
    "hypothesis_confidence",
    "load_conventions",
    "normalize_route",
    "parse_ddl",
    "parse_predicates",
    "plan_case",
    "propose_fix",
    "validate_diff",
]
