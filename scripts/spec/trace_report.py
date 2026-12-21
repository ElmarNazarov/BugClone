# SPDX-License-Identifier: Apache-2.0
"""Render the traceability JSON of ``check_traceability.py`` as a Markdown evidence report (SDD-02, SDD-11).

Usage::

    uv run python scripts/spec/check_traceability.py --release --json > trace.json   # exit 1 while gaps exist
    uv run python scripts/spec/trace_report.py trace.json --out docs/evidence/evidence-traceability-report.md

The report restates the JSON: coverage per requirement family, the release gate result and its gaps,
uncovered requirements, requirements verified by evidence (benchmark, review, inspection, drill,
measurement) with the state of their evidence, and every recorded evidence entry. It adds titles
from ``specs/requirements.yaml`` and the Master revision state; it computes no coverage of its own.
Exit status: ``0`` on success, ``2`` when the input is not a traceability report.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import speclib

NON_TEST = ("benchmark", "review", "inspection", "drill", "measurement", "demo")


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _evidence_state(items: list[dict[str, Any]]) -> str:
    if not items:
        return "missing"
    if any(speclib.evidence_accepted(item) for item in items):
        return "accepted"
    return "pending: " + ", ".join(f"{item.get('result', '?')} by {item.get('by', '?')}" for item in items)


def render(report: dict[str, Any], requirements: dict[str, Any], manifest: dict[str, Any], source: str) -> str:
    per_id: dict[str, Any] = report["requirements"]
    titles = {rid: str(info.get("title", "")) for rid, info in requirements.items()}
    evidence = {rid: list(info.get("evidence") or []) for rid, info in requirements.items()}
    lines = [
        "# Evidence: traceability report (SDD-02, SDD-11)",
        "",
        "> **Generated report, pending maintainer acceptance.** Rendered by `scripts/spec/trace_report.py`",
        f"> from `{source}`; it restates `check_traceability.py` and accepts nothing.",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Master revision | `{manifest.get('revision', '?')}`, approved: `{manifest.get('approved', False)}` |",
        f"| Release gate | scope `{report['scope']}`: **{'passed' if report['ok'] else 'failed'}** "
        f"({len(report['release_gaps'])} gap(s)) |"
        if report["release"]
        else "| Release gate | not evaluated (coverage report only) |",
        f"| Test files scanned | {report['files_scanned']} |",
        f"| Tests carrying requirement IDs | {report['tests_with_ids']} |",
        f"| Errors / warnings | {len(report['errors'])} / {len(report['warnings'])} |",
        "",
        "## Coverage by family",
        "",
        "| Family | Total | Covered by tests | Covered via acceptance groups | "
        "Not covered by tests (evidence-only or uncovered) | Evidence recorded | Evidence accepted |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for kind in speclib.KINDS:
        bucket = report["summary"].get(kind)
        if not bucket:
            continue
        ids = [rid for rid in per_id if speclib.id_kind(rid) == kind]
        recorded = sum(1 for rid in ids if evidence.get(rid))
        accepted = sum(1 for rid in ids if any(speclib.evidence_accepted(e) for e in evidence.get(rid, [])))
        lines.append(
            f"| {kind} | {bucket['total']} | {bucket['tested']} | {bucket['via_acceptance']} | "
            f"{bucket['uncovered']} | {recorded} | {accepted} |"
        )
    if report["release"]:
        lines += ["", f"## Release gaps (scope `{report['scope']}`)", ""]
        lines += [f"* {_cell(gap)}" for gap in report["release_gaps"]] or ["None."]
    uncovered = [rid for rid, info in per_id.items() if info["coverage"] == "uncovered"]
    lines += ["", "## Requirements without tests or acceptance links", ""]
    if uncovered:
        lines += ["| ID | Scope | Verification | Title |", "|---|---|---|---|"]
        for rid in speclib.sort_ids(uncovered):
            info = per_id[rid]
            lines.append(f"| {rid} | {info['scope']} | {', '.join(info['verification'])} | {_cell(titles.get(rid))} |")
    else:
        lines.append("None.")
    by_evidence = [rid for rid, info in per_id.items() if any(v in NON_TEST for v in info["verification"])]
    lines += [
        "",
        "## Requirements verified by evidence",
        "",
        "Requirements whose verification method includes a benchmark, review, inspection, drill, "
        "measurement or demo, with the state of their evidence (`accepted` needs a passing entry accepted "
        "by a maintainer).",
        "",
        "| ID | Scope | Verification | Coverage | Evidence | Title |",
        "|---|---|---|---|---|---|",
    ]
    for rid in speclib.sort_ids(by_evidence):
        info = per_id[rid]
        lines.append(
            f"| {rid} | {info['scope']} | {', '.join(info['verification'])} | {info['coverage']} | "
            f"{_cell(_evidence_state(evidence.get(rid, [])))} | {_cell(titles.get(rid))} |"
        )
    recorded_ids = [rid for rid in per_id if evidence.get(rid)]
    lines += ["", "## Recorded evidence entries", ""]
    if recorded_ids:
        lines += ["| ID | Result | By | Accepted | Recorded | Reference |", "|---|---|---|---|---|---|"]
        for rid in speclib.sort_ids(recorded_ids):
            for item in evidence[rid]:
                lines.append(
                    f"| {rid} | {item.get('result', '')} | {_cell(item.get('by', ''))} | "
                    f"{item.get('accepted', False)} | {item.get('recorded', '')} | `{_cell(item.get('ref', ''))}` |"
                )
    else:
        lines.append("None.")
    for title, entries in (("Errors", report["errors"]), ("Warnings", report["warnings"])):
        if entries:
            lines += ["", f"## {title}", ""] + [f"* {_cell(e)}" for e in entries]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render check_traceability.py --json as Markdown.")
    parser.add_argument("report", type=Path, help="JSON written by check_traceability.py --json")
    parser.add_argument("--root", type=Path, default=speclib.repo_root())
    parser.add_argument("--out", type=Path, default=None, help="Markdown file (default: stdout)")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        missing = [key for key in ("requirements", "summary", "release_gaps", "errors") if key not in report]
    except (OSError, ValueError) as exc:
        missing = [type(exc).__name__]
    if missing:
        print(
            f"error: {args.report} is not a check_traceability.py --json report ({', '.join(missing)})", file=sys.stderr
        )
        return 2
    requirements = speclib.load_requirements(root).get("requirements", {})
    manifest_path = root / speclib.REVISION_MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    text = render(report, requirements, manifest, args.report.name)
    if args.out:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    else:
        speclib.configure_stdout()
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
