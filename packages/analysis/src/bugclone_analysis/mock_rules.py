# SPDX-License-Identifier: Apache-2.0
"""Deterministic MockProvider rules for the analysis roles (CI default, no network).

Registered through the ``bugclone.llm.mock_rules`` entry point so that a MockProvider created by
``get_provider`` answers analysis prompts with useful, reproducible outputs:

* planner - picks the unique candidate operation whose name/summary overlaps the report wording;
* investigator - points at the guard/arithmetic line in the provided snippets that mentions the
  predicate fields or failure markers;
* reviewer - flags missing preconditions, actions or negative controls;
* fix proposer - known patterns: a non-cumulative quantity guard (``if qty > o.ordered`` while
  ``o.shipped += qty``) and arithmetic over a NULL-able field named in the report.

Rules only read the escaped evidence JSON of the request; they never execute anything.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from bugclone_analysis.predicates import stem, stems_related, words
from bugclone_analysis.roles import (
    FIX_PROMPT,
    INVESTIGATOR_PROMPT,
    NO_CHOICE,
    PLANNER_PROMPT,
    REVIEWER_PROMPT,
    decode_evidence,
)
from bugclone_domain.models.llm import SanitizedModelRequest

_GENERIC = frozenset(
    {"id", "get", "post", "put", "patch", "delete", "api", "the", "and", "for", "with", "item", "items", "data"}
)
_GUARD_RE = re.compile(
    r"^(?P<indent>\s*)if\s*(?P<open>\(?)\s*(?P<new>[A-Za-z_][\w.]*)\s*>\s*(?P<obj>[A-Za-z_]\w*)\.(?P<limit>[A-Za-z_]\w*)"
    r"\s*(?P<close>\)?)\s*(?P<tail>[:{])\s*$"
)
_NULL_FIELD_RE = re.compile(
    r"\b(?:null|NULL|None|missing)\s+([a-z_][a-z0-9_]*)|\b([a-z_][a-z0-9_]*)\s+(?:is|was)\s+(?:null|NULL|None)\b"
)


def _context(request: SanitizedModelRequest) -> dict[str, Any] | None:
    if not request.prompt_version.startswith("bugclone.analysis."):
        return None
    user = next((m.content for m in request.messages if m.role == "user"), "")
    return decode_evidence(user)


def _stems(text: str) -> set[str]:
    return {stem(w) for w in words(text) if w not in _GENERIC and not w.isdigit() and len(w) > 2}


def _case_text(ctx: dict[str, Any]) -> str:
    case = ctx.get("case") or {}
    parts = [str(case.get(k) or "") for k in ("title", "expected", "observed", "description")]
    parts.extend(str(e.get("text", "")) for e in ctx.get("evidence", []) if isinstance(e, dict))
    return "\n".join(parts)


def _pick(candidates: list[dict[str, Any]], report: set[str]) -> str:
    scored = []
    for cand in candidates:
        own = _stems(f"{cand.get('operation_id', '')} {cand.get('summary', '')} {cand.get('path', '')}")
        scored.append((sum(1 for s in own if any(stems_related(s, r) for r in report)), str(cand.get("operation_id"))))
    scored.sort(key=lambda pair: -pair[0])
    if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        return scored[0][1]
    return NO_CHOICE


def planner_rule(request: SanitizedModelRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
    if request.prompt_version != PLANNER_PROMPT:
        return None
    ctx = _context(request)
    if ctx is None:
        return None
    report = _stems(_case_text(ctx))
    trigger = _pick(ctx.get("trigger_candidates", []), report)
    observe = _pick(ctx.get("observe_candidates", []), report)
    evidence = [e["id"] for e in ctx.get("evidence", []) if isinstance(e, dict) and "id" in e][:3]
    return {
        "trigger_operation_id": trigger,
        "observe_operation_id": observe,
        "rationale": "candidate whose name best overlaps the report wording"
        if trigger or observe
        else "no unique match",
        "evidence_refs": evidence if trigger or observe else [],
        "confidence": "LIKELY" if trigger or observe else "UNCERTAIN",
    }


def investigator_rule(request: SanitizedModelRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
    if request.prompt_version != INVESTIGATOR_PROMPT:
        return None
    ctx = _context(request)
    if ctx is None:
        return None
    fields = [f.lower() for f in ctx.get("fields", []) if isinstance(f, str)]
    markers = [m for m in ctx.get("markers", []) if isinstance(m, str)]
    best: tuple[int, str, int, str] | None = None
    for snippet in ctx.get("code_snippets", []):
        start = int(snippet.get("start_line", 1))
        for offset, line in enumerate(snippet.get("lines", [])):
            lowered = line.lower()
            score = 0
            if any(m in line for m in markers):
                score += 3
            if re.search(r"\bif\b", lowered) and re.search(r"[<>]=?", line):
                score += 1 + sum(1 for f in fields if f in lowered)
            if score > 1 and (best is None or score > best[0]):
                best = (score, str(snippet.get("path")), start + offset, line.strip())
    if best is None:
        return {"hypotheses": []}
    _, path, line_no, excerpt = best
    evidence = [
        e["id"]
        for e in ctx.get("evidence", [])
        if isinstance(e, dict) and e.get("id") in ("case-expected", "case-observed")
    ]
    predicate = str(ctx.get("predicate") or "the expected behaviour")
    return {
        "hypotheses": [
            {
                "statement": f"The logic at {path}:{line_no} does not enforce '{predicate}'.",
                "evidence_refs": evidence,
                "code_refs": [{"path": path, "line": line_no, "excerpt": excerpt[:400]}],
                "predicted_signal": "the oracle's expected checks fail on the bugged revision",
                "confidence": "LIKELY",
            }
        ]
    }


def reviewer_rule(request: SanitizedModelRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
    if request.prompt_version != REVIEWER_PROMPT:
        return None
    ctx = _context(request)
    if ctx is None:
        return None
    plan = ctx.get("plan") or {}
    findings: list[dict[str, Any]] = []
    if not plan.get("preconditions"):
        findings.append(
            {"severity": "warning", "message": "no precondition proves the target state exists", "check_id": ""}
        )
    if not plan.get("actions"):
        findings.append(
            {"severity": "warning", "message": "the plan only observes; it does not exercise a trigger", "check_id": ""}
        )
    if not plan.get("negative_control"):
        findings.append({"severity": "warning", "message": "no negative control fixture", "check_id": ""})
    findings.append(
        {"severity": "info", "message": f"{len(plan.get('expected', []))} expected check(s) reviewed", "check_id": ""}
    )
    return {"approve": not any(f["severity"] == "warning" for f in findings), "findings": findings}


# ------------------------------------------------------------------ fix patterns
def _hunks(path: str, start_line: int, old: list[str], new: list[str]) -> str:
    diff = list(difflib.unified_diff(old, new, fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="", n=3))
    if not diff:
        return ""
    out: list[str] = []
    for line in diff:
        m = re.match(r"^@@ -(\d+)(,\d+)? \+(\d+)(,\d+)? @@", line)
        if m:
            a = int(m.group(1)) + start_line - 1
            b = int(m.group(3)) + start_line - 1
            line = f"@@ -{a}{m.group(2) or ''} +{b}{m.group(4) or ''} @@"
        out.append(line)
    return "\n".join(out) + "\n"


def _cumulative_guard(lines: list[str]) -> tuple[list[str], str] | None:
    for index, line in enumerate(lines):
        m = _GUARD_RE.match(line)
        if not m:
            continue
        new, obj, limit = m.group("new"), m.group("obj"), m.group("limit")
        acc_re = re.compile(rf"\b{re.escape(obj)}\.(\w+)\s*\+=\s*{re.escape(new)}\b")
        acc = next((a.group(1) for a in (acc_re.search(x) for x in lines) if a), None)
        if acc is None or acc == limit:
            continue
        expr = f"{obj}.{acc} + {new} > {obj}.{limit}"
        open_, close = m.group("open"), m.group("close")
        updated = f"{m.group('indent')}if {open_}{expr}{close}{' ' if m.group('tail') == '{' else ''}{m.group('tail')}"
        changed = list(lines)
        changed[index] = updated
        return (
            changed,
            f"The guard only compares the new quantity with {limit}; it must include the already {acc} amount.",
        )
    return None


def _null_arithmetic(lines: list[str], fields: list[str], language: str) -> tuple[list[str], str] | None:
    changed = list(lines)
    touched = False
    coalesce = " ?? 0" if language != "python" else " or 0"
    for field in fields:
        attr_re = re.compile(
            rf"(?<![\w.])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\.{re.escape(field)}|[A-Za-z_]\w*\[['\"]{re.escape(field)}['\"]\])"
            r"(?![\w(\[])"
        )

        def wrap(match: re.Match[str], line: str) -> str:
            before = line[: match.start()].rstrip()
            after = line[match.end() :].lstrip()
            if before.endswith("(") and after.startswith(")"):
                return f"{match.group(1)}{coalesce}"  # sole call argument: parseFloat(x.f ?? 0)
            return f"({match.group(1)}{coalesce})"

        for index, line in enumerate(changed):
            if "??" in line or " or 0" in line or line.lstrip().startswith(("#", "//")):
                continue
            matches = list(attr_re.finditer(line))
            if not matches:
                continue
            in_call = any(
                line[: m.start()].rstrip().endswith("(") and line[m.end() :].lstrip().startswith(")") for m in matches
            )
            if not in_call and not re.search(r"[*+\-/]", line):
                continue
            changed[index] = attr_re.sub(lambda m, line=line: wrap(m, line), line)
            touched = True
    if not touched:
        return None
    return changed, f"Arithmetic uses {', '.join(fields)} without handling NULL; treat a missing value as 0."


def fix_rule(request: SanitizedModelRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
    if request.prompt_version != FIX_PROMPT:
        return None
    ctx = _context(request)
    if ctx is None:
        return None
    case_text = _case_text(ctx)
    null_fields = list(dict.fromkeys(a or b for a, b in _NULL_FIELD_RE.findall(case_text) if (a or b) not in _GENERIC))
    evidence = [e for e in ("case-expected", "case-observed") if e in ctx.get("evidence_ids", [])]
    for file in ctx.get("files", []):
        path = str(file.get("path"))
        lines = [str(x) for x in file.get("lines", [])]
        start = int(file.get("start_line", 1))
        language = "python" if path.endswith(".py") else "javascript"
        for attempt in (
            _cumulative_guard(lines),
            _null_arithmetic(lines, null_fields, language) if null_fields else None,
        ):
            if attempt is None:
                continue
            changed, rationale = attempt
            diff = _hunks(path, start, lines, changed)
            if diff:
                return {"diff": diff, "rationale": rationale, "evidence_refs": evidence, "confidence": "LIKELY"}
    return {
        "diff": "",
        "rationale": "no known fix pattern matched the provided code",
        "evidence_refs": [],
        "confidence": "UNCERTAIN",
    }


MOCK_RULES = [planner_rule, investigator_rule, reviewer_rule, fix_rule]
