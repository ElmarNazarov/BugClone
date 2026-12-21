# SPDX-License-Identifier: Apache-2.0
"""Convergence report: every claimed function against its evidence (Master §20.6, SDD-10).

Usage::

    uv run python scripts/spec/convergence.py --results results.json [--results-ref DOC] [--out REPORT.md] [--json]

A *claim* is a statement in the repository that something works:

* a task recorded ``done`` in ``specs/NNN-slug/tasks.md``;
* a feature whose ``spec.md`` status is ``implemented``, ``verified`` or ``accepted``;
* a requirement whose status in ``specs/requirements.yaml`` is ``implemented``, ``verified`` or ``accepted``.

Each claim is *supported* only by evidence: a test that passed in the given run (JUnit or a JSON file
written by ``analyze.py --save-results``) inside the task's files, or a recorded evidence item with
result ``pass``; ``verified``/``accepted`` additionally need evidence accepted by the maintainer. A file or
a line of code is never evidence (SDD-10). The derivation is the one of ``analyze.py``.

The report is an automated input to the independent review of SDD-10; it is not that review and
accepts nothing. Exit status: 0 when every claim is supported, 1 otherwise, 2 on usage errors.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree  # parses pytest's own JUnit output, never untrusted input

import analyze
import speclib

SCHEMA = "bugclone.convergence.v1"
CLAIMING_STATES = ("implemented", "verified", "accepted")


def _accepted(entry: dict[str, Any]) -> bool:
    return any(isinstance(i, dict) and speclib.evidence_accepted(i) for i in entry.get("evidence") or [])


def _passing_evidence(entry: dict[str, Any]) -> str | None:
    for item in entry.get("evidence") or []:
        if isinstance(item, dict) and item.get("result") == "pass":
            return str(item.get("ref"))
    return None


def task_claims(analyses: list[analyze.FeatureAnalysis]) -> list[dict[str, Any]]:
    claims = []
    for feature in analyses:
        for task in feature.tasks:
            if task.recorded != "done":
                continue
            claims.append(
                {
                    "kind": "task",
                    "id": task.task_id,
                    "feature": feature.feature_id,
                    "title": task.title,
                    "supported": task.derived == "done",
                    "proof": dict(task.proven),
                    "missing": list(task.unproven),
                }
            )
    return claims


def feature_claims(
    root: Path, analyses: list[analyze.FeatureAnalysis], requirements: dict[str, Any]
) -> list[dict[str, Any]]:
    claims = []
    for path, feature in zip(speclib.feature_dirs(root), analyses, strict=True):
        meta = speclib.load_feature(path).spec_meta or {}
        status = str(meta.get("status") or "")
        if status not in CLAIMING_STATES:
            continue
        missing = [t.task_id for t in feature.tasks if t.derived != "done"]
        if status in ("verified", "accepted"):
            declared = [str(i) for i in [*(meta.get("requirements") or []), *(meta.get("acceptance") or [])]]
            missing += [i for i in declared if not _accepted(requirements.get(i) or {})]
        claims.append(
            {
                "kind": "feature",
                "id": feature.feature_id,
                "feature": feature.feature_id,
                "title": feature.title,
                "status": status,
                "supported": not missing,
                "proof": {t.task_id: "done by evidence" for t in feature.tasks if t.derived == "done"},
                "missing": missing,
            }
        )
    return claims


def requirement_claims(requirements: dict[str, Any], analyses: list[analyze.FeatureAnalysis]) -> list[dict[str, Any]]:
    proven: dict[str, str] = {}
    for feature in analyses:
        for task in feature.tasks:
            for req_id, proof in task.proven.items():
                proven.setdefault(req_id, proof)
    claims = []
    for req_id in speclib.sort_ids(requirements):
        entry = requirements[req_id] or {}
        status = str(entry.get("status") or "")
        if status not in CLAIMING_STATES:
            continue
        how = proven.get(req_id) or _passing_evidence(entry)
        needs_acceptance = status in ("verified", "accepted")
        supported = bool(how) and (not needs_acceptance or _accepted(entry))
        claims.append(
            {
                "kind": "requirement",
                "id": req_id,
                "feature": "",
                "title": str(entry.get("title") or ""),
                "status": status,
                "supported": supported,
                "proof": {req_id: how} if how else {},
                "missing": [] if supported else [("accepted evidence" if how else "passing test or evidence")],
            }
        )
    return claims


def build_report(root: Path, results: analyze.Results, ref: str | None) -> dict[str, Any]:
    requirements = speclib.load_requirements(root).get("requirements") or {}
    analyses = analyze.analyze(root, results)
    claims = (
        task_claims(analyses)
        + feature_claims(root, analyses, requirements)
        + requirement_claims(requirements, analyses)
    )
    tasks = [t for a in analyses for t in a.tasks]
    states = {s: sum(1 for t in tasks if t.recorded == s) for s in ("done", "in_progress", "planned", "blocked")}
    return {
        "schema_version": SCHEMA,
        "results": results.sources,
        "results_ref": ref,
        "features": len(analyses),
        "tasks": len(tasks),
        "tasks_by_recorded_state": states,
        "claims": len(claims),
        "supported": sum(1 for c in claims if c["supported"]),
        "unsupported": [c for c in claims if not c["supported"]],
        "converged": all(c["supported"] for c in claims) and results.available,
        "claim_list": claims,
    }


def render(report: dict[str, Any]) -> str:
    runs = (
        "; ".join(
            f"`{s.get('source')}` ({s.get('timestamp') or 'no timestamp'}: "
            f"{s.get('passed')} passed of {s.get('tests')})"
            for s in report["results"]
        )
        or "none (no claim can be supported)"
    )
    lines = [
        "# Convergence report (automated, SDD-10)",
        "",
        "> Generated by `scripts/spec/convergence.py`. It lists every claim the repository makes (tasks",
        "> recorded `done`, features and requirements in a claiming state) with the evidence that supports",
        "> it. It is an automated input to the independent review of SDD-10, not that review.",
        "",
        f"Test results: {runs}" + (f"; recorded in {report['results_ref']}" if report["results_ref"] else ""),
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Features | {report['features']} |",
        f"| Tasks (recorded state) | {report['tasks']} ({report['tasks_by_recorded_state']}) |",
        f"| Claims | {report['claims']} |",
        f"| Supported by evidence | {report['supported']} |",
        f"| Unsupported | {len(report['unsupported'])} |",
        f"| Converged | {'yes' if report['converged'] else 'no'} |",
        "",
        "## Claims",
        "",
        "| Kind | ID | Feature | Supported | Evidence (first proof per ID) | Missing |",
        "|---|---|---|---|---|---|",
    ]
    for claim in report["claim_list"]:
        proof = "; ".join(f"{k}: `{v}`" for k, v in list(claim["proof"].items())[:3])
        if len(claim["proof"]) > 3:
            proof += f"; +{len(claim['proof']) - 3} more"
        lines.append(
            f"| {claim['kind']} | {claim['id']} | {claim['feature'] or '-'} | {'yes' if claim['supported'] else 'NO'} "
            f"| {proof or '-'} | {', '.join(claim['missing']) or '-'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convergence report: claims against evidence (SDD-10).")
    parser.add_argument("--root", type=Path, default=speclib.repo_root())
    parser.add_argument("--results", type=Path, action="append", default=[], help="pytest JUnit XML or saved JSON")
    parser.add_argument("--results-ref", default=None, help="where the test run is recorded (evidence document)")
    parser.add_argument("--out", type=Path, default=None, help="write the Markdown report here")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    missing = [str(p) for p in args.results if not p.is_file()]
    if missing:
        print(f"error: results file(s) not found: {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        results = analyze.load_results(args.results)
    except (ElementTree.ParseError, json.JSONDecodeError) as exc:
        print(f"error: cannot read test results: {exc}", file=sys.stderr)
        return 2
    report = build_report(args.root.resolve(), results, args.results_ref)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(render(report), encoding="utf-8", newline="\n")
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(
            f"convergence: {report['claims']} claim(s), {report['supported']} supported, "
            f"{len(report['unsupported'])} unsupported"
        )
        for claim in report["unsupported"]:
            print(f"UNSUPPORTED {claim['kind']} {claim['id']}: missing {', '.join(claim['missing'])}")
        print("CONVERGED" if report["converged"] else "NOT CONVERGED")
    return 0 if report["converged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
