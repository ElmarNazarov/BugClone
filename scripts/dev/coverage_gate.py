# SPDX-License-Identifier: Apache-2.0
"""Unit-coverage gate for policy, oracle and state-machine code (Master §17).

Usage::

    uv run python scripts/dev/coverage_gate.py [--python build/coverage/python.json]
        [--rust build/coverage/rust.json] [--scope scripts/dev/coverage-scope.json] [--json] [--out FILE]

The scope file names the critical files per language and group (``policy``, ``oracle``,
``state_machine``) and the floor (``threshold_percent``). Inputs are the JSON reports of
coverage.py (``pytest --cov-branch --cov-report=json``) and cargo-llvm-cov (``cargo llvm-cov --json``).

Definition (documented in docs/evidence/section-17-checks-2026-12-22.md): the floor applies to the
**line coverage** of every listed file and of every group. Branch coverage is computed and reported
with the untaken branches of every file so the gaps can be reviewed; it is not part of the floor.
A listed file that is missing from a report fails the gate: it is never treated as covered.

Exit status: 0 when every listed file and group meets the floor, 1 when one does not (or a listed
file was not measured), 2 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "bugclone.coverage-gate.v1"
EXIT_OK, EXIT_FAILED, EXIT_BLOCKED = 0, 1, 2
DEFAULT_SCOPE = Path(__file__).resolve().with_name("coverage-scope.json")
GROUPS = ("policy", "oracle", "state_machine")
LANGUAGES = ("python", "rust")


class InputError(Exception):
    """A report or the scope file cannot be read."""


@dataclass
class FileCoverage:
    path: str
    lines: int = 0
    covered_lines: int = 0
    branches: int = 0
    covered_branches: int = 0
    missing_lines: list[int] = field(default_factory=list)
    branch_gaps: list[str] = field(default_factory=list)
    measured: bool = True

    @property
    def line_percent(self) -> float:
        return 100.0 if self.lines == 0 else 100.0 * self.covered_lines / self.lines

    @property
    def branch_percent(self) -> float | None:
        return None if self.branches == 0 else 100.0 * self.covered_branches / self.branches


def _norm(path: str) -> str:
    return path.replace("\\", "/")


def _match(reported: dict[str, Any], rel: str) -> Any | None:
    """The report entry of ``rel`` (exact relative path or an absolute path ending with it)."""
    wanted = _norm(rel)
    for key, value in reported.items():
        name = _norm(key)
        if name == wanted or name.endswith("/" + wanted):
            return value
    return None


def python_files(report: dict[str, Any], paths: list[str]) -> list[FileCoverage]:
    files = report.get("files")
    if not isinstance(files, dict):
        raise InputError("coverage.py report has no 'files' object")
    out: list[FileCoverage] = []
    for rel in paths:
        entry = _match(files, rel)
        if entry is None:
            out.append(FileCoverage(rel, measured=False))
            continue
        summary = entry.get("summary", {})
        gaps = [f"{src}->{dst}" for src, dst in entry.get("missing_branches", [])]
        out.append(
            FileCoverage(
                rel,
                lines=int(summary.get("num_statements", 0)),
                covered_lines=int(summary.get("covered_lines", 0)),
                branches=int(summary.get("num_branches", 0)),
                covered_branches=int(summary.get("covered_branches", 0)),
                missing_lines=sorted(int(n) for n in entry.get("missing_lines", [])),
                branch_gaps=gaps,
            )
        )
    return out


def _rust_branch_gaps(entry: dict[str, Any]) -> list[str]:
    """Untaken directions of llvm-cov branch records ``[line, col, end_line, end_col, true, false, ...]``."""
    gaps: list[str] = []
    for record in entry.get("branches", []):
        line, true_count, false_count = record[0], record[4], record[5]
        if true_count == 0:
            gaps.append(f"{line}:true")
        if false_count == 0:
            gaps.append(f"{line}:false")
    return gaps


def rust_files(report: dict[str, Any], paths: list[str]) -> list[FileCoverage]:
    try:
        entries = {str(f["filename"]): f for unit in report["data"] for f in unit["files"]}
    except (KeyError, TypeError) as exc:
        raise InputError("llvm-cov report has no data[].files[] entries") from exc
    out: list[FileCoverage] = []
    for rel in paths:
        entry = _match(entries, rel)
        if entry is None:
            out.append(FileCoverage(rel, measured=False))
            continue
        summary = entry.get("summary", {})
        lines, branches = summary.get("lines", {}), summary.get("branches", {})
        out.append(
            FileCoverage(
                rel,
                lines=int(lines.get("count", 0)),
                covered_lines=int(lines.get("covered", 0)),
                branches=int(branches.get("count", 0)),
                covered_branches=int(branches.get("covered", 0)),
                branch_gaps=_rust_branch_gaps(entry),
            )
        )
    return out


def _load(path: Path, what: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot read {what} {path}: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise InputError(f"{what} {path} is not a JSON object")
    return data


def evaluate(scope: dict[str, Any], reports: dict[str, dict[str, Any]]) -> dict[str, Any]:
    threshold = float(scope["threshold_percent"])
    readers = {"python": python_files, "rust": rust_files}
    languages: list[dict[str, Any]] = []
    failures: list[str] = []
    for language in LANGUAGES:
        if language not in reports:
            continue
        groups: list[dict[str, Any]] = []
        for group in GROUPS:
            paths = list(scope.get(language, {}).get(group, []))
            if not paths:
                continue
            files = readers[language](reports[language], paths)
            lines = sum(f.lines for f in files)
            covered = sum(f.covered_lines for f in files)
            branches = sum(f.branches for f in files)
            covered_branches = sum(f.covered_branches for f in files)
            line_percent = 100.0 if lines == 0 else 100.0 * covered / lines
            for f in files:
                if not f.measured:
                    failures.append(f"{language}/{group}: {f.path} was not measured")
                elif f.line_percent < threshold:
                    failures.append(f"{language}/{group}: {f.path} line coverage {f.line_percent:.1f}% < {threshold}%")
            if line_percent < threshold:
                failures.append(f"{language}/{group}: group line coverage {line_percent:.1f}% < {threshold}%")
            groups.append(
                {
                    "group": group,
                    "lines": lines,
                    "covered_lines": covered,
                    "line_percent": round(line_percent, 2),
                    "branches": branches,
                    "covered_branches": covered_branches,
                    "branch_percent": None if branches == 0 else round(100.0 * covered_branches / branches, 2),
                    "files": [
                        {
                            **asdict(f),
                            "line_percent": round(f.line_percent, 2),
                            "branch_percent": None if f.branch_percent is None else round(f.branch_percent, 2),
                        }
                        for f in files
                    ],
                }
            )
        languages.append({"language": language, "groups": groups})
    return {
        "schema": SCHEMA,
        "threshold_percent": threshold,
        "metric": "line coverage per file and per group; branch coverage reported",
        "status": "PASSED" if not failures else "FAILED",
        "failures": failures,
        "languages": languages,
    }


def _human(result: dict[str, Any]) -> str:
    out = [f"coverage gate: {result['status']} (floor {result['threshold_percent']}% line coverage)"]
    for language in result["languages"]:
        for group in language["groups"]:
            branch = "-" if group["branch_percent"] is None else f"{group['branch_percent']:.1f}%"
            name = f"{language['language']}/{group['group']}"
            out.append(f"{name}: lines {group['line_percent']:.1f}%, branches {branch}")
            for f in group["files"]:
                fb = "-" if f["branch_percent"] is None else f"{f['branch_percent']:.1f}%"
                state = "" if f["measured"] else " (NOT MEASURED)"
                out.append(f"  {f['path']}: lines {f['line_percent']:.1f}%, branches {fb}{state}")
    out.extend(f"FAIL {message}" for message in result["failures"])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scope", type=Path, default=DEFAULT_SCOPE)
    parser.add_argument("--python", type=Path, help="coverage.py JSON report")
    parser.add_argument("--rust", type=Path, help="cargo-llvm-cov JSON export")
    parser.add_argument("--json", action="store_true", help="print the JSON result")
    parser.add_argument("--out", type=Path, help="also write the JSON result to this file")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    try:
        scope = _load(args.scope, "scope file")
        reports = {}
        if args.python is not None:
            reports["python"] = _load(args.python, "coverage.py report")
        if args.rust is not None:
            reports["rust"] = _load(args.rust, "llvm-cov report")
        if not reports:
            raise InputError("pass --python and/or --rust")
        result = evaluate(scope, reports)
    except InputError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    text = json.dumps(result, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(text if args.json else _human(result))
    return EXIT_OK if result["status"] == "PASSED" else EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
