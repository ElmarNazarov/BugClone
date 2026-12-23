#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Assert a native demo summary (``run_native_demo.py --out``): the CI gate of the §19.8 native demo cases.

The known defect must be ``COMPLETED``/``VERIFIED_REPRODUCTION`` with 3/3 matched replays, a negative control
``PASS``, a signed capsule that ``bugclone capsule verify`` accepted with the signature verified, the device target
inside the capsule, and an offline replay that is ``VERIFIED_REPRODUCTION``, matches the capsule and whose own
negative control passed. The fixed build as the case must be ``COMPLETED``/``NO_REPRODUCTION`` without a capsule.
Prints every failed check and exits 1 when any fails. It only reads the summary; it decides no verdict.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def check(summary: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if summary.get("status") != "PASSED":
        problems.append(f"demo status is {summary.get('status')}: {summary.get('error')}")
    scenarios = {s.get("scenario"): s for s in summary.get("scenarios", [])}
    known = scenarios.get("known-defect")
    if known is None:
        problems.append("the known-defect scenario is missing")
    else:
        expect = {
            "status": "COMPLETED",
            "verdict": "VERIFIED_REPRODUCTION",
            "matched_replays": 3,
            "total_replays": 3,
            "negative_control": "PASS",
            "capsule_signature_verified": True,
            "replay_status": "COMPLETED",
            "replay_verdict": "VERIFIED_REPRODUCTION",
            "replay_matches_capsule": True,
            "replay_negative_control": "PASS",
            "met": True,
        }
        problems += [
            f"known-defect {k} = {known.get(k)!r}, expected {v!r}" for k, v in expect.items() if known.get(k) != v
        ]
        if known.get("export_gate") not in ("PASSED", "NEEDS_REVIEW"):
            # NEEDS_REVIEW: the privacy scan asks for a human review; the export approval in the demo is that review
            problems.append(f"known-defect export gate is {known.get('export_gate')!r}")
        if not known.get("capsule_id") or not known.get("capsule_manifest_hash"):
            problems.append("known-defect has no capsule id or manifest hash")
        files = set(known.get("capsule_files") or [])
        for required in (
            "app/device-target.json",
            "tests/oracle.yaml",
            "evidence/normalized-reference.json",
            "manifest.json",
        ):
            if required not in files:
                problems.append(f"the capsule lacks {required}")
        if known.get("replay_outcomes") != ["MATCHED_FAILURE"] * 3:
            problems.append(f"replay outcomes {known.get('replay_outcomes')}, expected 3 x MATCHED_FAILURE")
    negative = scenarios.get("negative-control")
    if negative is None:
        problems.append("the negative-control scenario is missing")
    else:
        if (negative.get("status"), negative.get("verdict")) != ("COMPLETED", "NO_REPRODUCTION"):
            problems.append(f"negative-control ended {negative.get('status')}/{negative.get('verdict')}")
        if negative.get("capsule_id"):
            problems.append("negative-control produced a capsule")
        if negative.get("export_gate") == "PASSED":
            problems.append("the negative-control run passed the export gate")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_native_demo.py <summary.json>", file=sys.stderr)
        return 2
    summary = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    problems = check(summary)
    for problem in problems:
        print(f"FAIL: {problem}")
    if not problems:
        known = next(s for s in summary["scenarios"] if s["scenario"] == "known-defect")
        print(
            f"OK {summary['platform']}: VERIFIED_REPRODUCTION 3/3, negative control PASS, "
            f"capsule {known['capsule_id']} (signature verified), replay VERIFIED_REPRODUCTION matching the capsule; "
            "fixed build NO_REPRODUCTION"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
