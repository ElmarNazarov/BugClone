# SPDX-License-Identifier: Apache-2.0
"""Collect requirement IDs from tests and report traceability coverage (Master §20.5, §20.6).

Sources of test evidence (static analysis only, nothing is imported or executed):

* Python: ``@pytest.mark.req("FR-01", "T-01")`` decorators on test functions/classes (including
  marks nested in ``pytest.param(..., marks=...)``) and ``pytestmark = pytest.mark.req(...)``
  assignments, found by AST-scanning every ``test_*.py`` / ``*_test.py`` file of the repository;
* Rust: ``// req: FR-28, T-07`` comments in ``*.rs`` files (attributed to the next ``fn``);
* TypeScript / JavaScript: test titles containing ``[FR-23]`` (or ``[FR-23, T-26]``) in
  ``test(...)``, ``it(...)`` and ``describe(...)`` calls of ``*.test.*`` / ``*.spec.*`` files.

Usage::

    uv run python scripts/spec/check_traceability.py              # coverage report
    uv run python scripts/spec/check_traceability.py --json       # machine-readable report
    uv run python scripts/spec/check_traceability.py --release    # release gate (core scope)
    uv run python scripts/spec/check_traceability.py --release --scope full

Exit status: 1 when tests reference unknown/malformed IDs, or (with ``--release``) when an in-scope
requirement verified by tests has no test, an in-scope requirement verified otherwise has no passing
evidence accepted by a maintainer (evidence recorded by an automated agent stays "pending"), a
requirement is blocked or stale, the Master revision is not approved, or a decision or ADR is not confirmed by
the maintainer.

The release gate reads the public approval records in ``specs/`` (the revision manifest and the decision
confirmations). When the internal specification is available it also checks that the Master text still has
the approved digest and that every decision of the register is confirmed; without it those two checks are
listed under SKIPPED with the reason.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import speclib

_ANY_ID = re.compile(r"^[A-Z]{1,4}-\d{1,3}$")
_RUST_REQ = re.compile(r"//\s*req:\s*([A-Z0-9 ,\-]+)")
_RUST_FN = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)")
_TS_CALL = re.compile(
    r"\b(?:test|it|describe)(?:\.(?:only|skip|todo|concurrent|serial|parallel|fixme|fail|slow|describe|step))*"
    r"\s*\(\s*(['\"`])((?:\\.|(?!\1)[^\\])*?)\1",
    re.DOTALL,
)
_TS_BRACKET = re.compile(r"\[([A-Z]{1,4}-\d{1,3}(?:\s*,\s*[A-Z]{1,4}-\d{1,3})*)\]")
PY_SUFFIXES = (".py",)
RS_SUFFIXES = (".rs",)
TS_TEST_RE = re.compile(r"\.(?:test|spec)\.(?:ts|tsx|mts|cts|js|jsx|mjs|cjs)$")
DEFAULT_EXCLUDES = ("examples", "benchmarks/suites")


@dataclass
class TestRef:
    node: str
    ids: list[str]
    language: str


@dataclass
class ScanResult:
    tests: list[TestRef] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    files_scanned: int = 0


# ----------------------------------------------------------------------------- python


def _is_req_mark(node: ast.AST) -> bool:
    """True for ``pytest.mark.req(...)`` / ``mark.req(...)`` call nodes."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "req"
        and (
            (isinstance(func.value, ast.Attribute) and func.value.attr == "mark")
            or (isinstance(func.value, ast.Name) and func.value.id == "mark")
        )
    )


def _mark_ids(call: ast.Call, where: str, problems: list[str]) -> list[str]:
    ids: list[str] = []
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            ids.append(arg.value)
        else:
            problems.append(f"{where}: req marker argument is not a string literal (cannot be traced statically)")
    if call.keywords:
        problems.append(f"{where}: req marker takes positional IDs only")
    if not call.args:
        problems.append(f"{where}: empty req marker")
    return ids


def _collect_marks(expr: ast.AST, where: str, problems: list[str]) -> list[str]:
    ids: list[str] = []
    for sub in ast.walk(expr):
        if _is_req_mark(sub):
            assert isinstance(sub, ast.Call)
            ids.extend(_mark_ids(sub, where, problems))
    return ids


def scan_python(path: Path, rel: str, result: ScanResult) -> None:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except (SyntaxError, UnicodeDecodeError) as exc:
        result.problems.append(f"{rel}: cannot parse ({type(exc).__name__})")
        return

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                node = f"{prefix}::{stmt.name}"
                ids: list[str] = []
                for deco in stmt.decorator_list:
                    ids.extend(_collect_marks(deco, node, result.problems))
                if ids:
                    result.tests.append(TestRef(node, ids, "python"))
                if isinstance(stmt, ast.ClassDef):
                    visit(stmt.body, node)
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets) and stmt.value is not None:
                    ids = _collect_marks(stmt.value, prefix, result.problems)
                    if ids:
                        result.tests.append(TestRef(prefix, ids, "python"))

    visit(tree.body, rel)


# ----------------------------------------------------------------------------- rust & typescript


def scan_rust(path: Path, rel: str, result: ScanResult) -> None:
    lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    for index, line in enumerate(lines):
        match = _RUST_REQ.search(line)
        if not match:
            continue
        ids = [part.strip() for part in match.group(1).split(",") if part.strip()]
        name = None
        for follow in lines[index + 1 : index + 8]:
            fn = _RUST_FN.search(follow)
            if fn:
                name = fn.group(1)
                break
        node = f"{rel}::{name}" if name else f"{rel}:{index + 1}"
        result.tests.append(TestRef(node, ids, "rust"))


def scan_typescript(path: Path, rel: str, result: ScanResult) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    for match in _TS_CALL.finditer(text):
        title = match.group(2)
        ids: list[str] = []
        for bracket in _TS_BRACKET.findall(title):
            ids.extend(part.strip() for part in bracket.split(","))
        if ids:
            line = text.count("\n", 0, match.start()) + 1
            result.tests.append(TestRef(f"{rel}:{line} {title.strip()[:80]}", ids, "typescript"))


def scan_repository(root: Path, *, excludes: tuple[str, ...] = DEFAULT_EXCLUDES) -> ScanResult:
    result = ScanResult()
    for path in speclib.iter_files(
        root,
        suffixes=PY_SUFFIXES + RS_SUFFIXES + (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"),
        exclude_top=excludes,
    ):
        rel = path.relative_to(root).as_posix()
        name = path.name
        if name.endswith(".py"):
            if name.startswith("test_") or name.endswith("_test.py"):
                result.files_scanned += 1
                scan_python(path, rel, result)
        elif name.endswith(".rs"):
            result.files_scanned += 1
            scan_rust(path, rel, result)
        elif TS_TEST_RE.search(name):
            result.files_scanned += 1
            scan_typescript(path, rel, result)
    return result


# ----------------------------------------------------------------------------- coverage


def _selector_matches(node: str, selectors: list[str]) -> bool:
    path = node.split("::", 1)[0].split(":", 1)[0]
    return any(path == s.rstrip("/") or path.startswith(s.rstrip("/") + "/") for s in selectors)


def build_report(root: Path, *, release: bool, scope: str, excludes: tuple[str, ...]) -> dict[str, Any]:
    requirements = speclib.load_requirements(root).get("requirements") or {}
    trace = speclib.load_traceability(root).get("trace") or {}
    scan = scan_repository(root, excludes=excludes)
    errors: list[str] = list(scan.problems)
    warnings: list[str] = []
    tests_by_id: dict[str, list[str]] = {}
    unknown: dict[str, list[str]] = {}
    for ref in scan.tests:
        for req_id in ref.ids:
            if not speclib.ID_RE.match(req_id):
                if _ANY_ID.match(req_id):
                    errors.append(f"{ref.node}: malformed requirement ID {req_id!r} (expected e.g. FR-01)")
                else:
                    errors.append(f"{ref.node}: invalid requirement ID {req_id!r}")
                continue
            if req_id not in requirements:
                unknown.setdefault(req_id, []).append(ref.node)
                continue
            tests_by_id.setdefault(req_id, []).append(ref.node)
    for req_id, nodes in sorted(unknown.items()):
        errors.append(f"unknown requirement ID {req_id} used by {len(nodes)} test(s), e.g. {nodes[0]}")

    scopes = ("core",) if scope == "core" else ("core", "full")
    per_id: dict[str, Any] = {}
    gaps: list[str] = []
    by_kind: dict[str, dict[str, int]] = {}
    for req_id in speclib.sort_ids(requirements):
        entry = requirements[req_id] or {}
        trace_entry = trace.get(req_id) or {}
        direct = sorted(set(tests_by_id.get(req_id, [])))
        via = sorted(acc for acc in trace_entry.get("acceptance", []) if tests_by_id.get(acc))
        verification = entry.get("verification") or []
        evidence = entry.get("evidence") or []
        selectors = trace_entry.get("test_selectors") or []
        outside = [node for node in direct if selectors and not _selector_matches(node, selectors)]
        if "test" in verification:
            state = "covered" if direct else ("covered_via_acceptance" if via else "uncovered")
        elif any(isinstance(item, dict) and speclib.evidence_accepted(item) for item in evidence):
            state = "evidence_accepted"
        else:
            state = "evidence_pending" if evidence else "evidence_missing"
        per_id[req_id] = {
            "scope": entry.get("scope"),
            "status": entry.get("status"),
            "verification": verification,
            "tests": direct,
            "via_acceptance": via,
            "outside_selectors": outside,
            "coverage": state,
            "evidence": [item.get("ref") for item in evidence if isinstance(item, dict)],
        }
        kind = speclib.id_kind(req_id)
        bucket = by_kind.setdefault(kind, {"total": 0, "tested": 0, "via_acceptance": 0, "uncovered": 0})
        bucket["total"] += 1
        if state == "covered":
            bucket["tested"] += 1
        elif state == "covered_via_acceptance":
            bucket["via_acceptance"] += 1
        else:
            bucket["uncovered"] += 1
        in_scope = entry.get("scope") in scopes
        if release and in_scope:
            if state in ("uncovered", "evidence_missing"):
                gaps.append(f"{req_id}: {state.replace('_', ' ')} ({', '.join(verification)})")
            elif state == "evidence_pending":
                results = ", ".join(
                    f"{item.get('result', 'no result')} by {item.get('by', 'unknown')}"
                    + ("" if item.get("accepted") else " (not accepted)")
                    for item in evidence
                    if isinstance(item, dict)
                )
                gaps.append(f"{req_id}: evidence not accepted ({results})")
            if entry.get("status") in ("blocked", "stale"):
                gaps.append(f"{req_id}: status {entry.get('status')}")
    for req_id, info in per_id.items():
        if info["outside_selectors"]:
            warnings.append(f"{req_id}: {len(info['outside_selectors'])} test(s) outside declared test_selectors")
    skipped: list[str] = []
    if release:
        gaps.extend(_approval_gaps(root, skipped))
    return {
        "ok": not errors and not (release and gaps),
        "release": release,
        "scope": scope,
        "files_scanned": scan.files_scanned,
        "tests_with_ids": len(scan.tests),
        "summary": by_kind,
        "requirements": per_id,
        "errors": errors,
        "release_gaps": gaps if release else [],
        "skipped": skipped,
        "warnings": warnings,
    }


def _approval_gaps(root: Path, skipped: list[str]) -> list[str]:
    """Release gaps from the maintainer's approval records (SDD-01, SDD-09)."""
    gaps: list[str] = []
    internal = speclib.internal_dir(root)
    manifest_rel = speclib.REVISION_MANIFEST.as_posix()
    manifest_path = root / speclib.REVISION_MANIFEST
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = loaded if isinstance(loaded, dict) else {}
    if manifest.get("approved") is not True:
        gaps.append(f"Master revision is not approved ({manifest_rel})")
    master = speclib.internal_path(root, speclib.MASTER_SPEC)
    if master is None:
        skipped.append(f"Master digest against {manifest_rel}: {speclib.INTERNAL_SKIP_REASON}")
    elif not master.is_file():
        gaps.append(f"Master spec not found: {speclib.MASTER_SPEC.as_posix()} in {internal}")
    elif speclib.file_digest(master) != manifest.get("sha256"):
        gaps.append(f"the Master text differs from the approved revision manifest ({manifest_rel}); re-baseline it")

    confirmations_rel = speclib.DECISION_CONFIRMATIONS.as_posix()
    record = speclib.load_decision_confirmations(root)
    if record is None:
        gaps.append(f"decision confirmation record missing or invalid ({confirmations_rel})")
        return gaps
    decisions, adrs = speclib.confirmed_decisions(record)
    for number in speclib.adr_numbers(root):
        if number not in adrs:
            gaps.append(f"ADR {number} is not confirmed by the maintainer ({confirmations_rel})")
    register = speclib.internal_path(root, speclib.DECISIONS)
    if register is None:
        skipped.append(f"decision register against {confirmations_rel}: {speclib.INTERNAL_SKIP_REASON}")
    elif not register.is_file():
        gaps.append(f"decision register not found: {speclib.DECISIONS.as_posix()} in {internal}")
    else:
        text = register.read_text(encoding="utf-8").replace("\r\n", "\n")
        for decision in speclib.register_decisions(text):
            if decision not in decisions:
                gaps.append(f"{decision} is not confirmed by the maintainer ({confirmations_rel})")
        for item in record["confirmations"]:
            row = str(item.get("change_log") or "") if isinstance(item, dict) else ""
            if not row or row not in text:
                when = item.get("date") if isinstance(item, dict) else "?"
                gaps.append(f"confirmation of {when} is not found in the change log of the decision register")
    return gaps


def render(report: dict[str, Any], *, verbose: bool) -> str:
    lines = [
        "BugClone traceability ("
        + (f"release gate, scope={report['scope']}" if report["release"] else "coverage report")
        + ")",
        f"  scanned {report['files_scanned']} test file(s); {report['tests_with_ids']} test(s) carry requirement IDs",
        f"  {'kind':<5} {'total':>5} {'tested':>7} {'via-acc':>8} {'open':>5}",
    ]
    for kind in speclib.KINDS:
        bucket = report["summary"].get(kind)
        if bucket:
            lines.append(
                f"  {kind:<5} {bucket['total']:>5} {bucket['tested']:>7} "
                f"{bucket['via_acceptance']:>8} {bucket['uncovered']:>5}"
            )
    if verbose:
        for req_id, info in report["requirements"].items():
            if info["tests"] or info["via_acceptance"]:
                lines.append(f"  {req_id}: {info['coverage']} -> {', '.join(info['tests'] or info['via_acceptance'])}")
    for warning in report["warnings"]:
        lines.append(f"WARNING: {warning}")
    for skipped in report.get("skipped", []):
        lines.append(f"SKIPPED: {skipped}")
    for gap in report["release_gaps"]:
        lines.append(f"GAP: {gap}")
    for error in report["errors"]:
        lines.append(f"ERROR: {error}")
    if report["release"]:
        lines.append(
            "RELEASE GATE PASSED" if report["ok"] else f"RELEASE GATE FAILED ({len(report['release_gaps'])} gap(s))"
        )
    else:
        lines.append("OK" if report["ok"] else "FAILED")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    speclib.configure_stdout()
    parser = argparse.ArgumentParser(description="Requirement traceability coverage from tests.")
    parser.add_argument("--root", type=Path, default=speclib.repo_root(), help="repository root")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    parser.add_argument("--release", action="store_true", help="fail when in-scope requirements lack tests/evidence")
    parser.add_argument("--scope", choices=speclib.SCOPES, default="core", help="release scope (default: core)")
    parser.add_argument("--verbose", "-v", action="store_true", help="list covered requirements and their tests")
    parser.add_argument(
        "--exclude", action="append", default=list(DEFAULT_EXCLUDES), help="top-level paths not scanned for tests"
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        report = build_report(root, release=args.release, scope=args.scope, excludes=tuple(args.exclude))
    except (OSError, speclib.DuplicateKeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render(report, verbose=args.verbose))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
