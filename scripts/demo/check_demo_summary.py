#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check a ``run_demo.py --summary-json`` file against what the demo case must show (CI gate).

Usage::

    uv run python scripts/demo/check_demo_summary.py SUMMARY.json

Every case must end with a signed capsule, an offline replay and a fix verification:
``COMPLETED`` / ``VERIFIED_REPRODUCTION`` with all replays matched and a passing negative control, the
capsule signature verified, the offline replay ``VERIFIED_REPRODUCTION`` matching the capsule with a
passing negative control, and ``VERIFIED_ON_PATCH`` on the fixed commit. The case's own demands come
from ``run_demo.CASES``: the evidence role, what the plan spans (``plan_profile``) and, for a case
with a cross-browser lab, a verified arm on the affected engine only (``judge_cross_browser``).

Prints one line per failed expectation; exit code 0 when there is none, 1 otherwise, 2 when the file
is unreadable or names an unknown case.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_demo


def problems(summary: dict[str, Any]) -> list[str]:
    """Expectations the summary does not meet (empty when the demo showed everything)."""
    case = run_demo.CASES[str(summary.get("case"))]
    want: list[tuple[str, Any]] = [
        ("run_status", "COMPLETED"),
        ("verdict", "VERIFIED_REPRODUCTION"),
        ("negative_control", "PASS"),
        ("capsule_signature_verified", True),
        ("offline_replay_verdict", "VERIFIED_REPRODUCTION"),
        ("offline_replay_matches_capsule", True),
        ("offline_negative_control", "PASS"),
        ("fix_verdict", "VERIFIED_ON_PATCH"),
    ]
    out = [f"{key}: {summary.get(key)!r} (expected {value!r})" for key, value in want if summary.get(key) != value]
    total, matched = int(summary.get("total_replays") or 0), int(summary.get("matched_replays") or 0)
    if total < 3 or matched != total:
        out.append(f"replays: {matched}/{total} matched (expected all of at least 3)")
    if case.evidence_role != "log" and summary.get("evidence_role") != case.evidence_role:
        out.append(f"evidence_role: {summary.get('evidence_role')!r} (expected {case.evidence_role!r})")
    spans = list(summary.get("plan_profile") or [])
    missing = [p for p in case.plan_profile if p not in spans]
    if missing:
        out.append(f"plan_profile: {spans} (missing {missing})")
    if case.default_plan == "analysis" and summary.get("plan_source") != "analysis":
        out.append(f"plan_source: {summary.get('plan_source')!r} (expected 'analysis')")
    if case.cross_browser:
        verdicts = dict(summary.get("arm_verdicts") or {})
        for browser in case.cross_browser:
            expected = "VERIFIED_REPRODUCTION" if browser == case.affected_browser else "NO_REPRODUCTION"
            if verdicts.get(browser) != expected:
                out.append(f"cross-browser {browser}: {verdicts.get(browser)!r} (expected {expected!r})")
        if summary.get("engine_specific") is not True:
            out.append(f"engine_specific: {summary.get('engine_specific')!r} (expected True)")
    return out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: check_demo_summary.py SUMMARY.json", file=sys.stderr)
        return 2
    try:
        summary = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        found = problems(summary)
    except (OSError, ValueError, KeyError) as exc:
        print(f"unreadable summary {args[0]}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for line in found:
        print(f"FAILED {summary.get('case')}: {line}")
    if not found:
        print(f"OK {summary.get('case')}: every expectation of the demo is met")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
