#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the FP-14 fault evidence of a reproduction capsule (read only, no execution).

The approved oracle of the capsule declares fault proxies (``fault_proxies``). For every declared proxy the capsule
must carry its fault-event log (``evidence/fault-events-<service>.json``, ``bugclone.fault-events.v1``) for the
same profile fingerprint, the launch template must place the same proxy, and the reproduction report must
summarize it. With ``--expect-failed PATH_PREFIX`` every verification replay must show exactly one failed
(injected) request below that path, and every negative-control attempt none.

    uv run python scripts/demo/check_fault_evidence.py capsule.bcz --expect-failed /events/evt-4071/

Exit 0 when the evidence holds; 1 with the reasons otherwise. Prints a JSON summary (no request bodies).
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import yaml

from bugclone_domain.models.faults import FaultEventLog, FaultProfile

ORACLE = "tests/oracle.yaml"
LAUNCH_TEMPLATE = "app/launch-template.yaml"
REPORT = "reports/reproduction-report.json"


def _member(archive: zipfile.ZipFile, name: str) -> bytes:
    matches = [n for n in archive.namelist() if n == name or n.endswith("/" + name)]
    if len(matches) != 1:
        raise KeyError(name)
    return archive.read(matches[0])


def check(capsule: Path, expect_failed: str | None) -> tuple[dict[str, Any], list[str]]:
    problems: list[str] = []
    summary: dict[str, Any] = {"capsule": capsule.name, "proxies": []}
    with zipfile.ZipFile(capsule) as archive:
        oracle = yaml.safe_load(_member(archive, ORACLE))
        profiles = [FaultProfile.model_validate(p) for p in oracle.get("fault_proxies") or []]
        if not profiles:
            return summary, ["the capsule's oracle declares no fault proxy"]
        template = yaml.safe_load(_member(archive, LAUNCH_TEMPLATE)) or {}
        placed = {
            FaultProfile.model_validate(p).target_service: FaultProfile.model_validate(p).fingerprint()
            for p in template.get("fault_proxies") or []
        }
        report = json.loads(_member(archive, REPORT))
        reported = {p.get("target_service"): p for p in report.get("fault_proxies") or []}
        for profile in profiles:
            service, fingerprint = profile.target_service, profile.fingerprint()
            entry: dict[str, Any] = {"target_service": service, "profile_fingerprint": fingerprint}
            if placed.get(service) != fingerprint:
                problems.append(f"{service}: the launch template does not place the oracle's fault proxy")
            try:
                log = FaultEventLog.model_validate_json(_member(archive, f"evidence/fault-events-{service}.json"))
            except KeyError:
                problems.append(f"{service}: evidence/fault-events-{service}.json is missing")
                summary["proxies"].append(entry)
                continue
            if log.profile_fingerprint != fingerprint:
                problems.append(f"{service}: the fault-event log belongs to another profile")
            actions: dict[str, int] = {}
            for event in log.events:
                actions[event.action] = actions.get(event.action, 0) + 1
            entry.update(events=len(log.events), dropped=log.dropped, actions=dict(sorted(actions.items())))
            section = reported.get(service)
            if section is None:
                problems.append(f"{service}: the reproduction report has no fault_proxies entry")
            else:
                if section.get("profile_fingerprint") != fingerprint or section.get("event_count") != len(log.events):
                    problems.append(f"{service}: the report's fault_proxies entry does not match the packaged log")
                attempts: dict[str, int] = dict(section.get("evaluation_attempts") or {})
                verify = {k: v for k, v in attempts.items() if k.startswith("eval:verify:")}
                negative = {k: v for k, v in attempts.items() if k.startswith("eval:negative")}
                entry.update(verification_attempts=len(verify), negative_control_attempts=len(negative))
                if expect_failed is not None:
                    failed: dict[int, int] = {}
                    for event in log.events:
                        if event.action == "failed" and (event.path or "").startswith(expect_failed):
                            failed[event.attempt or 0] = failed.get(event.attempt or 0, 0) + 1
                    per_verify = sorted(failed.get(n, 0) for n in verify.values())
                    per_negative = sorted(failed.get(n, 0) for n in negative.values())
                    entry.update(injected_per_verification=per_verify, injected_per_negative_control=per_negative)
                    if not verify or any(count != 1 for count in per_verify):
                        problems.append(f"{service}: a verification replay did not get exactly one injected failure")
                    if not negative or any(count != 0 for count in per_negative):
                        problems.append(f"{service}: a negative-control attempt got an injected failure")
            summary["proxies"].append(entry)
    return summary, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("capsule", type=Path)
    parser.add_argument("--expect-failed", metavar="PATH_PREFIX", default=None)
    args = parser.parse_args(argv)
    try:
        summary, problems = check(args.capsule, args.expect_failed)
    except (KeyError, zipfile.BadZipFile, ValueError) as exc:
        summary, problems = {"capsule": args.capsule.name}, [f"unreadable capsule: {type(exc).__name__}: {exc}"]
    summary["ok"] = not problems
    summary["problems"] = problems
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
