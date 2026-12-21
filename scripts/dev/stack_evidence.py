# SPDX-License-Identifier: Apache-2.0
"""Record evidence of a whole-stack run (``just evidence``).

Usage::

    uv run python scripts/dev/stack_evidence.py [--out build/evidence] [--root PATH]

Runs the end-to-end test ``tests/e2e/test_stack_e2e.py`` (compose up healthy, the front doors, the
demo cases from report to verified fix, teardown without leftovers) and writes three files named
``stack-<UTC timestamp>.*`` into ``--out``:

* ``.junit.xml``: pytest's own result file;
* ``.record.json``: what the test measured (front doors, one summary per demo case, timings,
  leftovers);
* ``.md``: host facts (OS, CPU count, Docker and Compose versions, image ids and sizes, git
  revision) and the results above.

The Markdown file only restates facts collected in this run. It names the tool that produced it and
says that it is not a review or an approval. A skipped or failed test is reported as such; nothing
is filled in.

Exit codes: 0 the test passed, 1 it failed, 2 BLOCKED (Docker or images missing, so the test was
skipped).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import xml.etree.ElementTree as ET  # parses the junit file this script asked pytest to write
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import devlib

IMAGES = (
    "bugclone/api:dev",
    "bugclone/worker:dev",
    "bugclone/web:dev",
    "bugclone/mcp:dev",
    "bugclone/runner:dev",
    "bugclone/engine:dev",
)
TEST = "tests/e2e/test_stack_e2e.py"


def _try(argv: list[str], root: Path, timeout: float = 60) -> str | None:
    try:
        return devlib.capture(argv, cwd=root, timeout=timeout).strip()
    except RuntimeError:
        return None


def host_facts(root: Path) -> dict[str, Any]:
    docker = devlib.find_tool("docker")
    git = devlib.find_tool("git")
    facts: dict[str, Any] = {
        "os": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "docker_server": None,
        "docker_os": None,
        "compose": None,
        "images": {},
        "git_revision": None,
        "git_dirty": None,
    }
    if docker:
        facts["docker_server"] = _try([docker, "version", "--format", "{{.Server.Version}}"], root)
        facts["docker_os"] = _try([docker, "info", "--format", "{{.OperatingSystem}} ({{.NCPU}} CPUs)"], root)
        facts["compose"] = _try([docker, "compose", "version", "--short"], root)
        for image in IMAGES:
            raw = _try([docker, "image", "inspect", "--format", "{{.Id}} {{.Size}}", image], root)
            if raw:
                image_id, size = raw.split()
                facts["images"][image] = {"id": image_id, "size_mb": round(int(size) / 1_000_000, 1)}
            else:
                facts["images"][image] = None
    if git:
        facts["git_revision"] = _try([git, "rev-parse", "HEAD"], root)
        status = _try([git, "status", "--porcelain"], root)
        facts["git_dirty"] = None if status is None else bool(status)
    return facts


def junit_counts(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "time_s": 0.0, "messages": []}
    root = ET.parse(path).getroot()  # noqa: S314 (pytest's own output file)
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    assert suite is not None
    messages = [
        f"{case.get('name')}: {child.tag}: {(child.get('message') or '').strip()[:300]}"
        for case in suite.iter("testcase")
        for child in case
        if child.tag in ("failure", "error", "skipped")
    ]
    return {
        "tests": int(suite.get("tests", 0)),
        "failures": int(suite.get("failures", 0)),
        "errors": int(suite.get("errors", 0)),
        "skipped": int(suite.get("skipped", 0)),
        "time_s": float(suite.get("time", 0.0)),
        "messages": messages,
    }


def outcome(counts: dict[str, Any], exit_code: int) -> str:
    if counts["failures"] or counts["errors"] or exit_code not in (0, 5):
        return "FAILED"
    if counts["tests"] == 0 or counts["skipped"] == counts["tests"]:
        return "BLOCKED"
    return "PASSED"


def render(
    started: datetime,
    finished: datetime,
    facts: dict[str, Any],
    counts: dict[str, Any],
    record: dict[str, Any] | None,
    result: str,
    exit_code: int,
) -> str:
    lines = [
        f"# Stack evidence {started.strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "Produced by `scripts/dev/stack_evidence.py` (`just evidence`), which ran "
        f"`{TEST}` once. This file restates what that run measured; it is not a review or an approval.",
        "",
        "| Item | Value |",
        "|---|---|",
        f"| Started / finished (UTC) | {started.isoformat(timespec='seconds')} / "
        f"{finished.isoformat(timespec='seconds')} |",
        f"| Result | **{result}** (pytest exit code {exit_code}) |",
        f"| Tests | {counts['tests']} run, {counts['failures']} failed, {counts['errors']} errors, "
        f"{counts['skipped']} skipped, {counts['time_s']:.1f} s |",
        f"| Host OS | {facts['os']} ({facts['machine']}, {facts['cpu_count']} logical CPUs) |",
        f"| Docker | server {facts['docker_server']}, {facts['docker_os']}; Compose {facts['compose']} |",
        f"| Python | {facts['python']} |",
        f"| Git revision | {facts['git_revision']}{' (uncommitted changes)' if facts['git_dirty'] else ''} |",
        "",
        "## Images",
        "",
        "| Image | Id | Size (MB, `docker image inspect` .Size) |",
        "|---|---|---|",
    ]
    for image, info in facts["images"].items():
        lines.append(f"| `{image}` | {info['id'][:19] if info else 'missing'} | {info['size_mb'] if info else '-'} |")
    if counts["messages"]:
        lines += ["", "## Test messages", ""] + [f"* {m}" for m in counts["messages"]]
    if record:
        timings = record.get("timings_s") or {}
        lines += [
            "",
            "## Measured",
            "",
            "| Item | Value |",
            "|---|---|",
            f"| Compose project | `{record.get('project')}` (ephemeral loopback ports) |",
            f"| Front doors (API `/readyz`, web `/login`, MCP `initialize`) | {record.get('front_doors', 'not run')} |",
            f"| Stack torn down without leftovers | {record.get('completed')} |",
        ]
        for name, seconds in timings.items():
            lines.append(f"| Time: {name} | {float(seconds):.1f} s |")
        cases = record.get("cases") or {}
        if cases:
            lines += ["", "## Demo cases", ""]
            lines += [
                "| Case | Status | Seconds | Verdict | Replays | Minimal dataset | Fix |",
                "|---|---|---|---|---|---|---|",
            ]
            for name, entry in cases.items():
                lines.append(_case_row(name, entry))
            for name, entry in cases.items():
                lines += _case_details(name, entry)
        if "leftovers" in record:
            lines += ["", f"Resources left after teardown: {json.dumps(record['leftovers'], sort_keys=True)}"]
    return "\n".join(lines) + "\n"


def _case_row(name: str, entry: dict[str, Any]) -> str:
    demo = entry.get("summary") or {}
    if not demo:
        reason = str(entry.get("reason") or "")[:200].replace("|", "/")
        status = f"{entry.get('status')} at {entry.get('step', '-')}"
        return f"| `{name}` | {status} | {entry.get('seconds', '-')} | {reason} | | | |"
    return (
        f"| `{name}` | {entry.get('status')} | {entry.get('seconds')} "
        f"| {demo.get('verdict')} ({demo.get('run_status')}) "
        f"| {demo.get('matched_replays')}/{demo.get('total_replays')}, negative control {demo.get('negative_control')} "
        f"| {demo.get('final_rows')} of {demo.get('baseline_rows')} rows ({demo.get('dataset_status')}) "
        f"| {demo.get('fix_verdict')} |"
    )


def _case_details(name: str, entry: dict[str, Any]) -> list[str]:
    demo = entry.get("summary") or {}
    if not demo:
        return []
    lines = [
        "",
        f"### `{name}` ({demo.get('profile')})",
        "",
        f"* Plan: {demo.get('plan_source')} (`{demo.get('plan_id')}`).",
        f"* Capsule: {demo.get('capsule_bytes')} bytes, manifest `{demo.get('capsule_manifest_hash')}`, signature "
        f"verified {demo.get('capsule_signature_verified')}.",
        f"* Offline replay: {demo.get('offline_replay_verdict')}, matches capsule "
        f"{demo.get('offline_replay_matches_capsule')}, negative control {demo.get('offline_negative_control')}.",
        f"* Fix verification: {demo.get('fix_verdict')} on `{str(demo.get('fixed_commit'))[:12]}`.",
        "* Approvals decided: "
        + ", ".join(str(a.get("approval_type")) for a in demo.get("approvals", []))
        + " (operator approval given non-interactively by the test).",
    ]
    demo_timings = demo.get("timings_s") or {}
    if demo_timings:
        lines.append("* Step timings (s): " + ", ".join(f"{k} {v}" for k, v in demo_timings.items()) + ".")
    return lines


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--out", type=Path, default=None, help="output directory (default <root>/build/evidence)")
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="run only this demo case (repeatable; the front-door test always runs)",
    )
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    out: Path = (args.out or root / "build" / "evidence").resolve()
    out.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    stem = out / f"stack-{started.strftime('%Y%m%dT%H%M%SZ')}"
    junit, record_path, report = (
        stem.with_suffix(".junit.xml"),
        stem.with_suffix(".record.json"),
        stem.with_suffix(".md"),
    )
    facts = host_facts(root)
    env = dict(os.environ)
    env["BUGCLONE_E2E_RECORD"] = str(record_path)
    pytest_argv = [sys.executable, "-m", "pytest", "-q", TEST, "-m", "e2e", "-s", "-p", "no:cacheprovider"]
    pytest_argv.append(f"--junitxml={junit}")
    if args.case:
        pytest_argv += ["-k", " or ".join(["front_doors", *(f"[{name}]" for name in args.case)])]
    exit_code = devlib.run(pytest_argv, cwd=root, env=env)
    finished = datetime.now(UTC)
    counts = junit_counts(junit)
    record = json.loads(record_path.read_text(encoding="utf-8")) if record_path.is_file() else None
    result = outcome(counts, exit_code)
    report.write_text(render(started, finished, facts, counts, record, result, exit_code), encoding="utf-8")
    print(f"{result}: evidence written to {report}")
    return {"PASSED": devlib.EXIT_OK, "BLOCKED": devlib.EXIT_BLOCKED}.get(result, devlib.EXIT_FAILED)


if __name__ == "__main__":
    raise SystemExit(main())
