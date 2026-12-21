#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Measure the demo on the NFR-01 small host profile: four CPU threads and a 16 GiB memory budget.

Usage::

    uv run python scripts/dev/small_profile.py [--case demo-order-system ...] [--cpuset 0-3]
                                               [--memory-budget-gib 16] [--interval 2] [--out FILE]

Starts the local stack with ``compose.small.yaml`` (every service pinned to ``--cpuset`` with memory
limits, one job at a time) under a throw-away project ``bctest-small-<random>`` with ephemeral
loopback ports and a temporary ``BUGCLONE_HOME``, runs each demo case with ``run_demo`` (the
operator approvals given non-interactively, as ``just demo --yes``), and samples ``docker stats``
of the stack and of the sandboxes its worker creates while the demos run. Sandbox containers are
pinned to the same CPU threads (``docker update --cpuset-cpus``) as soon as the sampler sees them,
so the whole workload shares four threads. Image builds run inside the Docker daemon (BuildKit) and
cannot be pinned; that limitation is part of the report. The stack is torn down afterwards.

The report (``--out``, JSON) holds the host facts, the profile, per-case verdicts and timings, and
the memory / CPU peaks and means. Exit codes: 0 every demo verified and the peak memory stayed within
the budget; 1 a demo failed or the budget was exceeded; 2 blocked (Docker or images missing).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import devlib

ROOT = devlib.repo_root()
sys.path.insert(0, str(ROOT / "scripts" / "demo"))

import run_demo  # noqa: E402  (scripts/demo is not a package)
import stack as stack_mod  # noqa: E402

GIB = 1024**3
_UNITS = {"b": 1, "kib": 1024, "mib": 1024**2, "gib": GIB, "kb": 1000, "mb": 1000**2, "gb": 1000**3}


def parse_bytes(text: str) -> int:
    """``docker stats`` sizes such as ``170.1MiB`` or ``1.5GiB`` -> bytes."""
    match = re.fullmatch(r"\s*([0-9.]+)\s*([a-zA-Z]+)\s*", text)
    if not match:
        raise ValueError(f"not a size: {text!r}")
    return int(float(match.group(1)) * _UNITS[match.group(2).lower()])


def parse_cpu(text: str) -> float:
    """``docker stats`` CPU such as ``15.98%`` -> threads in use (1.0 = one thread)."""
    return float(text.strip().rstrip("%") or 0) / 100.0


@dataclass
class Sample:
    at_s: float
    containers: int
    memory_bytes: int
    cpu_threads: float


@dataclass
class Sampler:
    docker: str
    project: str
    cpuset: str
    interval_s: float
    started: float = field(default_factory=time.monotonic)
    samples: list[Sample] = field(default_factory=list)
    pinned: set[str] = field(default_factory=set)
    pin_failures: int = 0
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def _ids(self, label: str) -> list[str]:
        proc = subprocess.run(
            [self.docker, "ps", "-q", "--filter", f"label={label}"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return proc.stdout.split()

    def sample_once(self) -> None:
        stack_ids = self._ids(f"com.docker.compose.project={self.project}")
        sandbox_ids = self._ids(f"{stack_mod.EXECUTOR_LABEL}={self.project}")
        for cid in sandbox_ids:
            if cid not in self.pinned:
                proc = subprocess.run(
                    [self.docker, "update", "--cpuset-cpus", self.cpuset, cid],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                self.pinned.add(cid)
                if proc.returncode != 0:
                    self.pin_failures += 1  # the container may have exited in between
        ids = sorted(set(stack_ids) | set(sandbox_ids))
        if not ids:
            return
        proc = subprocess.run(
            [self.docker, "stats", "--no-stream", "--format", "{{json .}}", *ids],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        memory = 0
        cpu = 0.0
        count = 0
        for line in proc.stdout.splitlines():
            try:
                row = json.loads(line)
                memory += parse_bytes(row["MemUsage"].split("/")[0])
                cpu += parse_cpu(row["CPUPerc"])
                count += 1
            except (ValueError, KeyError):
                continue
        self.samples.append(Sample(round(time.monotonic() - self.started, 1), count, memory, round(cpu, 3)))

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample_once()
            except subprocess.TimeoutExpired:
                pass
            self._stop.wait(self.interval_s)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="small-profile-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=180)

    def summary(self) -> dict[str, Any]:
        if not self.samples:
            return {"samples": 0}
        mem = [s.memory_bytes for s in self.samples]
        cpu = [s.cpu_threads for s in self.samples]
        return {
            "samples": len(self.samples),
            "interval_s": self.interval_s,
            "peak_memory_bytes": max(mem),
            "peak_memory_gib": round(max(mem) / GIB, 3),
            "mean_memory_gib": round(sum(mem) / len(mem) / GIB, 3),
            "peak_cpu_threads": max(cpu),
            "mean_cpu_threads": round(sum(cpu) / len(cpu), 3),
            "peak_containers": max(s.containers for s in self.samples),
            "sandbox_containers_pinned": len(self.pinned),
            "pin_failures": self.pin_failures,
        }


def host_facts(docker: str) -> dict[str, Any]:
    info = json.loads(devlib.capture([docker, "info", "--format", "{{json .}}"], cwd=ROOT, timeout=60))
    return {
        "os": platform.platform(),
        "logical_cpus_host": os.cpu_count(),
        "docker_server": info.get("ServerVersion"),
        "docker_cpus": info.get("NCPU"),
        "docker_memory_gib": round(int(info.get("MemTotal", 0)) / GIB, 2),
    }


def run(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    docker = devlib.find_tool("docker")
    if docker is None:
        return devlib.EXIT_BLOCKED, {"error": "docker CLI not found"}
    project = args.project_name or f"bctest-small-{uuid.uuid4().hex[:8]}"
    home = Path(tempfile.mkdtemp(prefix="bcs-"))
    stack = stack_mod.Stack(
        docker=docker, root=ROOT, project=project, ephemeral_ports=True, worker_id=project, small=True
    )
    missing = stack_mod.missing_images(stack)
    if missing:
        return devlib.EXIT_BLOCKED, {"error": f"images missing: {', '.join(missing)}; run `just build-images`"}
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "host": host_facts(docker),
        "profile": {
            "compose_overlay": "infrastructure/compose/compose.small.yaml",
            "cpuset": args.cpuset,
            "memory_budget_gib": args.memory_budget_gib,
            "worker_concurrency": 1,
        },
        "project": project,
        "cases": {},
    }
    sampler = Sampler(docker=docker, project=project, cpuset=args.cpuset, interval_s=args.interval)
    code = devlib.EXIT_OK
    previous_cpuset = os.environ.get("BUGCLONE_SMALL_CPUSET")
    os.environ["BUGCLONE_SMALL_CPUSET"] = args.cpuset  # read by compose.small.yaml through Stack.env()
    try:
        started = time.monotonic()
        info = stack_mod.up(stack, home=home, timeout_s=args.up_timeout)
        report["compose_up_wait_s"] = round(time.monotonic() - started, 2)
        sampler.start()
        for case in args.case:
            options = run_demo.DemoOptions(
                api_url=info["api_url"],
                home=home,
                work_dir=home / f"demo-{case}",
                approve_all=True,
                interactive=False,
                case=case,
                stack_project=project,
                timeout_s=args.timeout,
            )
            began = time.monotonic()
            try:
                summary = asyncio.run(run_demo.run_demo(options, out=lambda _line: None))
                report["cases"][case] = {
                    "status": "passed",
                    "seconds": round(time.monotonic() - began, 1),
                    "verdict": summary.verdict,
                    "fix_verdict": summary.fix_verdict,
                    "offline_replay": summary.offline_replay_verdict,
                    "timings_s": summary.timings_s,
                }
            except run_demo.DemoError as exc:
                code = devlib.EXIT_FAILED
                report["cases"][case] = {
                    "status": "failed",
                    "seconds": round(time.monotonic() - began, 1),
                    "step": exc.step,
                    "reason": exc.reason[:500],
                }
    except stack_mod.StackError as exc:
        code = devlib.EXIT_BLOCKED if exc.blocked else devlib.EXIT_FAILED
        report["error"] = str(exc)[:2000]
    finally:
        sampler.stop()
        report["resources"] = sampler.summary()
        try:
            stack_mod.down(stack, volumes=True)
            report["leftovers"] = stack_mod.leftover_resources(stack)
        except stack_mod.StackError as exc:
            report["teardown_error"] = str(exc)
        run_demo._remove_tree(home)
        if previous_cpuset is None:
            os.environ.pop("BUGCLONE_SMALL_CPUSET", None)
        else:
            os.environ["BUGCLONE_SMALL_CPUSET"] = previous_cpuset
    peak = report["resources"].get("peak_memory_bytes", 0)
    report["within_memory_budget"] = bool(peak) and peak <= args.memory_budget_gib * GIB
    if code == devlib.EXIT_OK and not report["within_memory_budget"]:
        code = devlib.EXIT_FAILED
    report["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    return code, report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--case", action="append", choices=sorted(run_demo.CASES), help="demo case (repeatable)")
    parser.add_argument("--cpuset", default="0-3", help="CPU threads for the stack and its sandboxes")
    parser.add_argument("--memory-budget-gib", type=float, default=16.0)
    parser.add_argument("--interval", type=float, default=2.0, help="seconds between docker stats samples")
    parser.add_argument("--timeout", type=float, default=3600.0, help="per-demo time limit in seconds")
    parser.add_argument("--up-timeout", type=int, default=420)
    parser.add_argument("--project-name", help="compose project (default bctest-small-<random>)")
    parser.add_argument("--out", type=Path, help="write the JSON report here")
    return parser


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    args = _parser().parse_args(argv)
    args.case = args.case or [run_demo.DEFAULT_CASE]
    code, report = run(args)
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
