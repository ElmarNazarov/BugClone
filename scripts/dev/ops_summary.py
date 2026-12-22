#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Markdown table of the Master §19.7 operational-target reports of one ops-targets run.

Usage::

    python3 scripts/dev/ops_summary.py <reports-dir> [--json]

Reads, wherever they are below ``<reports-dir>``: the ``bugclone_bench nfr ops-latency`` report
(``ops-api-latency.json``), the lease-recovery report of ``scripts/dev/ops_targets.py``
(``lease-recovery.json``), the backup-profile drill of ``scripts/dev/ops_targets.py backup-drill``
(``backup-drill.json``: RPO and RTO of the production-grade backup profile) and the NFR-19 drill's
``restore.json``. Standard library only (the
summary job does not install the workspace). A report that is missing is listed as "not measured";
nothing is filled in.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

LATENCY_TARGET_MS = 500.0
LEASE_TARGET_S = 300.0
RTO_TARGET_S = 7200.0
RPO_TARGET_S = 900.0


def _find(root: Path, name: str) -> dict[str, Any] | None:
    for path in sorted(root.rglob(name)):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None


def rows(root: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    latency = _find(root, "ops-api-latency.json")
    if latency is None:
        out.append({"target": "read API p95 <= 500 ms at 50 clients", "measured": "not measured", "verdict": "-"})
    else:
        for profile in latency.get("results", {}).get("profiles", []):
            overall = profile["overall"]
            worst = max((e["p95_ms"] for e in profile["endpoints"].values() if e["p95_ms"] is not None), default=None)
            out.append(
                {
                    "target": f"read API p95 <= 500 ms at 50 clients ({profile['profile']} profile)",
                    "measured": (
                        f"p50 {overall['p50_ms']} / p95 {overall['p95_ms']} / p99 {overall['p99_ms']} ms; worst "
                        f"endpoint p95 {worst} ms; {profile['throughput_rps']} req/s; "
                        f"error rate {profile['error_rate']}"
                    ),
                    "verdict": (
                        profile["status"]
                        if profile.get("role", "acceptance") == "acceptance"
                        else f"informational, not gated ({profile['status']} vs 500 ms)"
                    ),
                }
            )
        if not latency.get("results", {}).get("profiles"):
            out.append(
                {"target": "read API p95 <= 500 ms at 50 clients", "measured": latency.get("verdict_reason", "?"),
                 "verdict": latency.get("verdict", "?")}
            )  # fmt: skip
    lease = _find(root, "lease-recovery.json")
    if lease is None:
        out.append({"target": "worker lease recovery <= 5 min", "measured": "not measured", "verdict": "-"})
    else:
        result = lease.get("result", {})
        killed = result.get("killed") or {}
        out.append(
            {
                "target": "worker lease recovery <= 5 min",
                "measured": (
                    f"killed {killed.get('status', '?')} holder; heartbeat unhealthy after "
                    f"{result.get('heartbeat_unhealthy_s')} s; lease taken over after {result.get('recovery_s')} s; "
                    f"run {result.get('final_status')} {result.get('final_verdict')} "
                    f"{result.get('terminal_after_kill_s')} s after the kill; verified runs for the case "
                    f"{result.get('verified_runs_for_case')}; killed worker's sandboxes " + _orphans(result)
                ),
                "verdict": lease.get("verdict", "?"),
            }
        )
    drill = _find(root, "restore.json")
    if drill is None:
        out.append({"target": "recovery drill RTO <= 2 h (NFR-19 drill)", "measured": "not measured", "verdict": "-"})
    else:
        rto = drill.get("rto_seconds_restore_to_verified_service")
        out.append(
            {
                "target": "recovery drill RTO <= 2 h (NFR-19 drill)",
                "measured": f"{rto} s restore start to verified service on a separate runner",
                "verdict": "PASS" if isinstance(rto, (int, float)) and rto <= RTO_TARGET_S else "FAIL",
            }
        )
    profile = _find(root, "backup-drill.json")
    if profile is None:
        out.append(
            {"target": "RPO <= 15 min, RTO <= 2 h (production-grade backup profile)", "measured": "not measured",
             "verdict": "-"}
        )  # fmt: skip
    else:
        result = profile.get("result", {})
        rpo = result.get("rpo") or {}
        out.append(
            {
                "target": "RPO <= 15 min, RTO <= 2 h (production-grade backup profile)",
                "measured": (
                    f"backup every {profile.get('interval_s')} s; crash {rpo.get('crash_after_snapshot_s')} s after "
                    f"the last snapshot; data-loss window {rpo.get('data_loss_window_s')} s "
                    f"({rpo.get('writes_lost')} of {rpo.get('writes_acknowledged')} writes lost); profile worst case "
                    f"{result.get('profile_rpo_bound_s')} s; RTO {result.get('rto_s')} s (database and home lost, "
                    "restored from the newest backup)"
                ),
                "verdict": profile.get("verdict", "?"),
            }
        )
    return out


def _orphans(result: dict[str, Any]) -> str:
    leftovers = result.get("killed_worker_leftovers")
    if leftovers is None:
        return "not checked"
    if any(leftovers.values()):
        return "LEFT: " + ", ".join(f"{len(v)} {k}" for k, v in sorted(leftovers.items()) if v)
    return f"removed {result.get('orphans_removed_after_kill_s')} s after the kill"


def markdown(table: list[dict[str, Any]]) -> str:
    lines = ["## Stage 28 operational targets (Master §19.7)", "", "| Target | Measured | Verdict |", "|---|---|---|"]
    lines += [f"| {r['target']} | {r['measured']} | {r['verdict']} |" for r in table]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    table = rows(Path(argv[0]))
    print(json.dumps(table, indent=2) if "--json" in argv[1:] else markdown(table))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
