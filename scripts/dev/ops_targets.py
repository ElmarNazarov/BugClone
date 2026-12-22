#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Master §19.7 operational targets on the Compose reference stack (FP-27, stage 28).

Usage::

    uv run python scripts/dev/ops_targets.py latency        [--out-dir DIR] [--load-processes N]
    uv run python scripts/dev/ops_targets.py lease-recovery [--case demo-order-system] [--out FILE]

Both subcommands start the local stack (``infrastructure/compose/compose.local.yaml``, PostgreSQL
``metadata-db``, API container, worker container) under a throw-away project ``bctest-ops-<random>``
with ephemeral loopback ports and a temporary ``BUGCLONE_HOME``, measure, and tear the stack down
(volumes and sandboxes included). Images must exist (``just build-images``).

``latency`` — "metadata and queue p95 read API <= 500 ms at 50 concurrent clients": runs
``python -m bugclone_bench nfr ops-latency --api-url <stack> --token-file <home>/token`` against the
running stack (see ``bugclone_bench.nfr.ops_latency`` for the profiles and the endpoint mix).

``lease-recovery`` — "worker heartbeat/lease recovery <= 5 min after simulated failure":

1. a second worker (``docker compose run`` of the ``worker`` service with its own
   ``BUGCLONE_WORKER_ID``) joins the stack; both workers' restart policies are set to ``no`` so a
   killed worker stays dead;
2. the demo (``scripts/demo/run_demo.py``, operator approvals given as with ``--yes``) submits a
   reproduce run; the run row is polled in PostgreSQL (status, lease owner) every 0.5 s;
3. when the run is in a work stage (``--kill-stages``, default BASELINE, SEARCHING, VERIFYING) and
   has been for ``--kill-delay`` seconds, the worker holding its lease is killed with SIGKILL
   (``docker kill``: no shutdown hook, no lease release, sandboxes left as they are);
4. measured from the kill: when the API reports the killed worker unhealthy (heartbeat), when the
   surviving worker owns the run's lease (**recovery**), and when the run reaches a terminal state;
5. checked afterwards: the demo's verdict, that the case has exactly one ``VERIFIED_REPRODUCTION``
   run and no duplicated oracle invocation, and which sandbox resources of the killed worker are left.

PASS needs recovery <= 300 s, the run COMPLETED with the demo's expected verdict, and no duplicate.
Leftover sandboxes of the killed worker are reported, not hidden; they do not change the verdict of
the §19.7 lease target (the stage 24 orphan-cleanup gate is a separate requirement).

Exit codes: 0 target met, 1 target missed or a step failed, 2 blocked (Docker or images missing).
Only synthetic demo data is used; tokens are never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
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

LEASE_TARGET_S = 300.0
TERMINAL = frozenset({"COMPLETED", "CANCELLED", "FAILED", "BUDGET_EXHAUSTED", "POLICY_DENIED"})
DEFAULT_KILL_STAGES = ("BASELINE", "SEARCHING", "VERIFYING")
RUN_SQL = (
    "select id, status, coalesce(lease_owner, ''), case_id, coalesce(verdict, ''), attempt_no "
    "from runs where kind = 'reproduce' order by created_at desc limit 1"
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def host_facts() -> dict[str, Any]:
    return {
        "platform": platform.platform(terse=True),
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "commit": os.environ.get("GITHUB_SHA") or _git_head(),
        "runner": os.environ.get("RUNNER_NAME"),
        "image": f"{os.environ.get('ImageOS', '')} {os.environ.get('ImageVersion', '')}".strip() or None,
    }


def _git_head() -> str | None:
    try:
        return devlib.capture(["git", "rev-parse", "HEAD"], cwd=ROOT, timeout=30).strip() or None
    except RuntimeError:
        return None


def new_stack(prefix: str = "bctest-ops") -> tuple[Any, Path]:
    docker = devlib.find_tool("docker")
    if docker is None:
        raise stack_mod.StackError("docker CLI not found", blocked=True)
    project = f"{prefix}-{uuid.uuid4().hex[:8]}"
    stack = stack_mod.Stack(docker=docker, root=ROOT, project=project, ephemeral_ports=True, worker_id=f"{project}-a")
    return stack, Path(tempfile.mkdtemp(prefix="bco-"))


def teardown(stack: Any, home: Path, report: dict[str, Any], extra_containers: list[str]) -> None:
    for name in extra_containers:
        subprocess.run([stack.docker, "rm", "-f", "-v", name], capture_output=True, timeout=120, check=False)
    try:
        report["teardown"] = stack_mod.down(stack, volumes=True)
    except stack_mod.StackError as exc:
        report["teardown_error"] = str(exc)[:500]
    run_demo._remove_tree(home)


# ------------------------------------------------------------------------------------- latency
def cmd_latency(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    report: dict[str, Any] = {"measure": "ops-latency", "started_at": utc_now(), "host": host_facts()}
    try:
        stack, home = new_stack()
    except stack_mod.StackError as exc:
        return devlib.EXIT_BLOCKED, {**report, "error": str(exc)}
    report["project"] = stack.project
    code = devlib.EXIT_OK
    try:
        began = time.monotonic()
        info = stack_mod.up(stack, home=home, timeout_s=args.up_timeout)
        report["compose_up_wait_s"] = round(time.monotonic() - began, 2)
        argv = [
            sys.executable, "-m", "bugclone_bench", "nfr", "ops-latency",
            "--api-url", info["api_url"], "--token-file", info["token_file"],
            "--out", str(args.out_dir), "--label", args.label,
        ]  # fmt: skip
        if args.load_processes:
            argv += ["--load-processes", str(args.load_processes)]
        if args.requests:
            argv += ["--requests", str(args.requests)]
        proc = subprocess.run(argv, cwd=ROOT, timeout=args.timeout, check=False)
        report["bench_exit_code"] = proc.returncode
        code = proc.returncode
        report["api_container_stats"] = _container_stats(stack)
    except stack_mod.StackError as exc:
        code = devlib.EXIT_BLOCKED if exc.blocked else devlib.EXIT_FAILED
        report["error"] = str(exc)[:2000]
    finally:
        teardown(stack, home, report, [])
    report["finished_at"] = utc_now()
    return code, report


def _container_stats(stack: Any) -> list[str]:
    try:
        ids = devlib.capture(stack.compose("ps", "-q"), cwd=ROOT, env=stack.env(), timeout=60).split()
        out = devlib.capture(
            [stack.docker, "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}} {{.MemUsage}}", *ids],
            cwd=ROOT,
            timeout=60,
        )
        return out.strip().splitlines()
    except RuntimeError:
        return []


# ------------------------------------------------------------------------------ lease recovery
@dataclass
class RunRow:
    id: str
    status: str
    owner: str
    case_id: str
    verdict: str
    attempt_no: str


@dataclass
class Timeline:
    events: list[dict[str, Any]] = field(default_factory=list)
    _last: tuple[str, str] | None = None

    def observe(self, t: float, row: RunRow) -> None:
        key = (row.status, row.owner)
        if key != self._last:
            self.events.append({"t_s": round(t, 3), "status": row.status, "lease_owner": row.owner or None})
            self._last = key


class Psql:
    def __init__(self, stack: Any) -> None:
        self.stack = stack
        self.env = stack.env()

    def query(self, sql: str) -> list[list[str]]:
        argv = self.stack.compose(
            "exec", "-T", "metadata-db", "psql", "-U", "bugclone", "-d", "bugclone", "-At", "-F", "|", "-c", sql
        )
        out = devlib.capture(argv, cwd=ROOT, env=self.env, timeout=60)
        return [line.split("|") for line in out.splitlines() if line.strip()]

    def latest_run(self) -> RunRow | None:
        rows = self.query(RUN_SQL)
        return RunRow(*rows[0][:6]) if rows else None


def _api_get(api_url: str, token: str, path: str) -> Any:
    request = urllib.request.Request(  # noqa: S310 - loopback URL of the stack under test
        f"{api_url}/api/v1{path}", headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
        return json.loads(response.read().decode("utf-8"))


def _workers(api_url: str, token: str) -> dict[str, dict[str, Any]]:
    try:
        return {w["id"]: w for w in _api_get(api_url, token, "/admin/workers")}
    except Exception:  # the measurement goes on; a missed sample is just a missed sample
        return {}


def start_second_worker(stack: Any, worker_id: str, name: str) -> str:
    argv = stack.compose(
        "run", "--detach", "--no-deps", "--name", name, "-e", f"BUGCLONE_WORKER_ID={worker_id}", "worker"
    )
    out = devlib.capture(argv, cwd=ROOT, env=stack.env(), timeout=300).strip().splitlines()
    return out[-1].strip() if out else name


def compose_container(stack: Any, service: str) -> str:
    ids = devlib.capture(stack.compose("ps", "-q", service), cwd=ROOT, env=stack.env(), timeout=60).split()
    if not ids:
        raise stack_mod.StackError(f"no running {service} container")
    return ids[0]


class DemoThread(threading.Thread):
    def __init__(self, options: Any) -> None:
        super().__init__(daemon=True)
        self.options = options
        self.summary: Any = None
        self.error: str | None = None
        self.seconds: float | None = None

    def run(self) -> None:
        began = time.monotonic()
        try:
            self.summary = asyncio.run(run_demo.run_demo(self.options, out=lambda _line: None))
        except run_demo.DemoError as exc:
            self.error = f"{exc.step}: {exc.reason[:400]}"
        except Exception as exc:  # reported, never swallowed silently
            self.error = f"{type(exc).__name__}: {str(exc)[:400]}"
        self.seconds = round(time.monotonic() - began, 1)


def lease_verdict(result: dict[str, Any]) -> tuple[str, str]:
    recovery = result.get("recovery_s")
    if result.get("killed") is None:
        return "FAIL", "no worker was killed (the run never held a lease in a kill stage)"
    if recovery is None:
        return "FAIL", "the surviving worker never took over the run's lease"
    problems: list[str] = []
    if recovery > LEASE_TARGET_S:
        problems.append(f"recovery {recovery} s > {LEASE_TARGET_S:.0f} s")
    if result.get("final_status") != "COMPLETED":
        problems.append(f"run ended {result.get('final_status')}")
    if result.get("expected_verdict") and result.get("final_verdict") != result["expected_verdict"]:
        problems.append(f"verdict {result.get('final_verdict')} != {result['expected_verdict']}")
    if result.get("verified_runs_for_case", 0) > 1 or result.get("duplicate_oracle_keys", 0) > 0:
        problems.append("duplicate verified result")
    if problems:
        return "FAIL", "; ".join(problems)
    return "PASS", f"lease recovered {recovery} s after the kill (target <= {LEASE_TARGET_S:.0f} s); run COMPLETED"


def cmd_lease(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    report: dict[str, Any] = {
        "measure": "lease-recovery",
        "requirement": "FP-27 (Master §19.7 worker heartbeat/lease recovery <= 5 min)",
        "started_at": utc_now(),
        "host": host_facts(),
        "case": args.case,
        "kill_stages": list(args.kill_stages),
        "kill_delay_s": args.kill_delay,
    }
    try:
        stack, home = new_stack()
    except stack_mod.StackError as exc:
        return devlib.EXIT_BLOCKED, {**report, "error": str(exc), "verdict": "BLOCKED"}
    worker_a = stack.worker_id
    worker_b = f"{stack.project}-b"
    b_name = f"{stack.project}-worker-b"
    report.update({"project": stack.project, "workers": [worker_a, worker_b]})
    result: dict[str, Any] = {"expected_verdict": None}
    code = devlib.EXIT_OK
    try:
        info = stack_mod.up(stack, home=home, timeout_s=args.up_timeout)
        token = Path(info["token_file"]).read_text(encoding="utf-8").strip()
        start_second_worker(stack, worker_b, b_name)
        containers = {worker_a: compose_container(stack, "worker"), worker_b: b_name}
        for container in containers.values():
            devlib.capture([stack.docker, "update", "--restart=no", container], cwd=ROOT, timeout=60)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            seen = _workers(info["api_url"], token)
            if all(seen.get(w, {}).get("state") == "healthy" for w in containers):
                break
            time.sleep(2)
        else:
            raise stack_mod.StackError(
                f"both workers did not report healthy: {sorted(_workers(info['api_url'], token))}"
            )
        demo_case = run_demo.CASES[args.case]
        result["expected_verdict"] = "VERIFIED_REPRODUCTION"  # run_demo requires it for every demo case
        result["case_profile"] = demo_case.profile
        options = run_demo.DemoOptions(
            api_url=info["api_url"],
            home=home,
            work_dir=home / "demo",
            approve_all=True,
            interactive=False,
            case=args.case,
            stack_project=stack.project,
            timeout_s=args.timeout,
            offline_replay=False,
            verify_fix=False,
        )
        demo = DemoThread(options)
        psql = Psql(stack)
        timeline = Timeline()
        t0 = time.monotonic()
        demo.start()
        stage_since: float | None = None
        kill_mono = 0.0
        survivor = ""
        killed: dict[str, Any] | None = None
        unhealthy_at: float | None = None
        reclaimed_at: float | None = None
        row: RunRow | None = None
        while True:
            now = time.monotonic()
            if now - t0 > args.timeout:
                raise stack_mod.StackError("lease-recovery measurement timed out")
            row = psql.latest_run()
            if row is not None:
                timeline.observe(now - t0, row)
                if killed is None:
                    in_stage = row.status in args.kill_stages and row.owner in containers
                    stage_since = (stage_since or now) if in_stage else None
                    if in_stage and stage_since is not None and now - stage_since >= args.kill_delay:
                        victim = row.owner
                        devlib.capture([stack.docker, "kill", "--signal", "KILL", containers[victim]], cwd=ROOT)
                        killed = {
                            "worker": victim,
                            "at_utc": utc_now(),
                            "t_s": round(time.monotonic() - t0, 3),
                            "status": row.status,
                            "run_id": row.id,
                            "attempt_no": row.attempt_no,
                        }
                        kill_mono = time.monotonic()
                        survivor = worker_b if victim == worker_a else worker_a
                else:
                    if reclaimed_at is None and row.owner == survivor:
                        reclaimed_at = time.monotonic()
                    if unhealthy_at is None:
                        state = _workers(info["api_url"], token).get(killed["worker"], {}).get("state")
                        if state and state != "healthy":
                            unhealthy_at = time.monotonic()
                    if row.status in TERMINAL and reclaimed_at is not None:
                        break
                    if time.monotonic() - kill_mono > args.recovery_timeout:
                        break
                if killed is None and row.status in TERMINAL:
                    break  # finished before any kill stage was seen
            if killed is None and not demo.is_alive():
                break
            time.sleep(0.5)
        result["killed"] = killed
        if killed is not None:
            result["survivor"] = survivor
            result["heartbeat_unhealthy_s"] = round(unhealthy_at - kill_mono, 3) if unhealthy_at else None
            result["recovery_s"] = round(reclaimed_at - kill_mono, 3) if reclaimed_at else None
            result["terminal_after_kill_s"] = (
                round(time.monotonic() - kill_mono, 3) if row is not None and row.status in TERMINAL else None
            )
        demo.join(timeout=args.timeout)
        result["demo"] = {
            "error": demo.error,
            "seconds": demo.seconds,
            "verdict": getattr(demo.summary, "verdict", None),
            "timings_s": getattr(demo.summary, "timings_s", None),
        }
        final = psql.latest_run()
        if final is not None:
            result["final_status"] = final.status
            result["final_verdict"] = final.verdict or None
            result["final_attempt_no"] = final.attempt_no
            case_id, run_id = _sql_id(final.case_id), _sql_id(final.id)
            verified_sql = (
                "select count(*) from runs where verdict = 'VERIFIED_REPRODUCTION' "  # noqa: S608 - id checked
                f"and case_id = '{case_id}'"
            )
            verified = psql.query(verified_sql)
            result["verified_runs_for_case"] = int(verified[0][0]) if verified else 0
            duplicate_sql = (
                "select count(*) from (select logical_key from oracle_runs "  # noqa: S608 - ids checked by _sql_id
                f"where run_id = '{run_id}' group by logical_key having count(*) > 1) d"
            )
            duplicates = psql.query(duplicate_sql)
            result["duplicate_oracle_keys"] = int(duplicates[0][0]) if duplicates else 0
        result["timeline"] = timeline.events
        if killed is not None:
            label = f"label={stack_mod.EXECUTOR_LABEL}={killed['worker']}"
            result["killed_worker_leftovers"] = {
                kind: devlib.capture(argv, cwd=ROOT, timeout=60).split()
                for kind, argv in (
                    ("containers", [stack.docker, "ps", "-aq", "--filter", label]),
                    ("networks", [stack.docker, "network", "ls", "-q", "--filter", label]),
                    ("volumes", [stack.docker, "volume", "ls", "-q", "--filter", label]),
                )
            }
    except stack_mod.StackError as exc:
        code = devlib.EXIT_BLOCKED if exc.blocked else devlib.EXIT_FAILED
        result["error"] = str(exc)[:2000]
    except RuntimeError as exc:
        code = devlib.EXIT_FAILED
        result["error"] = str(exc)[:2000]
    finally:
        if result.get("killed"):
            stack_b = stack_mod.Stack(docker=stack.docker, root=ROOT, project=stack.project, worker_id=worker_b)
            for s in (stack_b,):  # the second worker's sandboxes are not covered by down()'s worker id
                try:
                    stack_mod.remove_sandboxes(s)
                except stack_mod.StackError:
                    pass
        teardown(stack, home, report, [b_name])
    report["result"] = result
    if "error" in result and code == devlib.EXIT_BLOCKED:
        verdict, reason = "BLOCKED", result["error"]
    else:
        verdict, reason = lease_verdict(result)
        if verdict != "PASS":
            code = devlib.EXIT_FAILED
    report["verdict"], report["verdict_reason"] = verdict, reason
    report["finished_at"] = utc_now()
    return code, report


def _sql_id(value: str) -> str:
    """Ids are UUIDv7 strings from our own database; refuse anything else before it reaches SQL."""
    if not value or any(c not in "0123456789abcdefABCDEF-" for c in value):
        raise RuntimeError("unexpected id format from the runs table")
    return value


# ----------------------------------------------------------------------------------------- CLI
def _stages(value: str) -> tuple[str, ...]:
    stages = tuple(s.strip().upper() for s in value.split(",") if s.strip())
    if not stages:
        raise argparse.ArgumentTypeError("give at least one run status")
    return stages


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    lat = sub.add_parser("latency", help="§19.7 read API p95 at 50 concurrent clients against the stack")
    lat.add_argument("--out-dir", type=Path, default=Path("build/ops-targets"))
    lat.add_argument("--label", default="ops-api-latency")
    lat.add_argument("--load-processes", type=int, default=None)
    lat.add_argument("--requests", type=int, default=None, help="measured requests per client and profile")
    lat.add_argument("--timeout", type=float, default=1800.0)
    lat.add_argument("--up-timeout", type=int, default=420)
    lat.add_argument("--out", type=Path, help="write the JSON run report here")
    lease = sub.add_parser("lease-recovery", help="§19.7 worker lease recovery after a SIGKILL")
    lease.add_argument("--case", choices=sorted(run_demo.CASES), default=run_demo.DEFAULT_CASE)
    lease.add_argument("--kill-stages", type=_stages, default=DEFAULT_KILL_STAGES)
    lease.add_argument("--kill-delay", type=float, default=3.0, help="seconds in a kill stage before the kill")
    lease.add_argument("--recovery-timeout", type=float, default=900.0)
    lease.add_argument("--timeout", type=float, default=2400.0)
    lease.add_argument("--up-timeout", type=int, default=420)
    lease.add_argument("--out", type=Path, help="write the JSON report here")
    return parser


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    args = _parser().parse_args(argv)
    code, report = cmd_latency(args) if args.command == "latency" else cmd_lease(args)
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
