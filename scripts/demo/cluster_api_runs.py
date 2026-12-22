# SPDX-License-Identifier: Apache-2.0
"""N concurrent reproduction runs through the product API on a cluster deployment (Master §19.7).

Used by ``.github/workflows/cluster-live.yml`` against the Helm install on the kind cluster, whose
worker runs in Kubernetes mode (``worker.runner.mode=kubernetes``). One fictional project and case
(``examples/demo-api``, synthetic data only) are prepared exactly like ``run_demo.py`` does, except that
the API service uses a prebuilt image (the cluster profile runs prebuilt pinned images only). Then
``--count`` runs of the approved plan are submitted at once and followed to their verdicts.

With ``--kubectl`` the script also samples the sandbox pods (``io.bugclone.managed=true``) to record
which nodes and RuntimeClasses each run's sandboxes used, and waits for every sandbox namespace to
be removed afterwards. Output: a JSON summary (``--summary-json``); nothing secret is printed.

Exit codes: 0 every run COMPLETED with VERIFIED_REPRODUCTION and every sandbox namespace was removed,
1 otherwise, 2 the setup failed.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shutil
import statistics
import subprocess
import sys
import tarfile
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_demo

from bugclone_domain.enums import RunProfile, RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import ProjectPatch, RunOut
from bugclone_sdk import BugCloneAPIError, BugCloneClient

MANAGED_SELECTOR = "io.bugclone.managed=true"
RUN_LABEL = "org.bugclone.run_id"
EXPECTED = Verdict.VERIFIED_REPRODUCTION


def use_prebuilt_image(manifest_text: str, service: str, image: str) -> str:
    """``bugclone.app.yaml`` with ``service`` running ``image`` instead of building from the snapshot."""
    data = yaml.safe_load(manifest_text)
    for svc in data.get("services", []):
        if svc.get("name") == service:
            svc.pop("build", None)
            svc["image"] = image
            break
    else:
        raise ValueError(f"service {service!r} not found in the app manifest")
    return yaml.safe_dump(data, sort_keys=False)


def rewrite_snapshot(src: Path, dest: Path, *, service: str, image: str) -> Path:
    """Copy a ``git archive`` tar, replacing ``bugclone.app.yaml`` (all other members unchanged)."""
    with tarfile.open(src) as tin, tarfile.open(dest, "w") as tout:
        found = False
        for member in tin.getmembers():
            if member.name in ("bugclone.app.yaml", "./bugclone.app.yaml") and member.isfile():
                handle = tin.extractfile(member)
                assert handle is not None
                data = use_prebuilt_image(handle.read().decode("utf-8"), service, image).encode("utf-8")
                info = tarfile.TarInfo(member.name)
                info.size, info.mode, info.mtime = len(data), member.mode, member.mtime
                tout.addfile(info, io.BytesIO(data))
                found = True
            else:
                tout.addfile(member, tin.extractfile(member) if member.isfile() else None)
    if not found:
        raise ValueError("bugclone.app.yaml is missing from the snapshot")
    return dest


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 2)


def _stats(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, max(0, round(0.95 * len(ordered)) - 1))]
    return {
        "min": round(ordered[0], 2),
        "median": round(statistics.median(ordered), 2),
        "p95": round(p95, 2),
        "max": round(ordered[-1], 2),
    }


def summarize(
    runs: list[dict[str, Any]], pods: dict[str, dict[str, Any]], *, wall_s: float, cleanup: dict[str, Any] | None
) -> dict[str, Any]:
    """Pure summary of the run records and pod samples (unit-tested)."""
    verdicts: dict[str, int] = {}
    for run in runs:
        verdicts[run.get("verdict") or "none"] = verdicts.get(run.get("verdict") or "none", 0) + 1
    by_run: dict[str, dict[str, set[str]]] = {}
    for pod in pods.values():
        entry = by_run.setdefault(
            pod.get("run_id") or "", {"nodes": set(), "runtime_classes": set(), "namespaces": set()}
        )
        if pod.get("node"):
            entry["nodes"].add(pod["node"])
        entry["runtime_classes"].add(pod.get("runtime_class") or "default")
        entry["namespaces"].add(pod.get("namespace") or "")
    node_counts: dict[str, int] = {}
    for pod in pods.values():
        if pod.get("node"):
            node_counts[pod["node"]] = node_counts.get(pod["node"], 0) + 1
    for run in runs:
        seen = by_run.get(run["id"], {"nodes": set(), "runtime_classes": set(), "namespaces": set()})
        run["nodes"] = sorted(seen["nodes"])
        run["runtime_classes"] = sorted(seen["runtime_classes"])
        run["sandbox_namespaces"] = len(seen["namespaces"])
    ok = [r for r in runs if r.get("status") == RunStatus.COMPLETED.value and r.get("verdict") == EXPECTED.value]
    durations = [r["duration_s"] for r in runs if r.get("duration_s") is not None]
    queued = [r["queue_s"] for r in runs if r.get("queue_s") is not None]
    deterministic = all(r.get("status") == RunStatus.COMPLETED.value and r.get("verdict") for r in runs)
    return {
        "runs": len(runs),
        "completed_with_expected_verdict": len(ok),
        "expected_verdict": EXPECTED.value,
        "all_runs_reached_a_verdict": deterministic,
        "verdicts": verdicts,
        "wall_s": round(wall_s, 2),
        "run_duration_s": _stats(durations),
        "queue_s": _stats(queued),
        "sandbox_pods_seen": len(pods),
        "sandbox_pods_per_node": dict(sorted(node_counts.items())),
        "runs_with_sandboxes_seen": sum(1 for r in runs if r["sandbox_namespaces"]),
        "runtime_classes": sorted({rc for r in runs for rc in r["runtime_classes"]}),
        "cleanup": cleanup,
        "details": runs,
    }


class PodSampler:
    """Polls the sandbox pods with kubectl (argv only) until stopped."""

    def __init__(self, kubectl: str, interval_s: float) -> None:
        self.kubectl = kubectl
        self.interval_s = interval_s
        self.pods: dict[str, dict[str, Any]] = {}
        self.samples = 0
        self.errors = 0
        self._stop = asyncio.Event()

    def _sample(self) -> None:
        proc = subprocess.run(
            [self.kubectl, "get", "pods", "-A", "-l", MANAGED_SELECTOR, "-o", "json"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            self.errors += 1
            return
        self.samples += 1
        for item in json.loads(proc.stdout).get("items", []):
            meta, spec = item.get("metadata") or {}, item.get("spec") or {}
            key = f"{meta.get('namespace')}/{meta.get('name')}"
            entry = self.pods.setdefault(key, {"namespace": meta.get("namespace")})
            entry["run_id"] = (meta.get("labels") or {}).get(RUN_LABEL, entry.get("run_id"))
            entry["role"] = (meta.get("labels") or {}).get("org.bugclone.role")
            entry["runtime_class"] = spec.get("runtimeClassName")
            if spec.get("nodeName"):
                entry["node"] = spec["nodeName"]

    async def run(self) -> None:
        while not self._stop.is_set():
            await asyncio.to_thread(self._sample)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except TimeoutError:
                continue

    def stop(self) -> None:
        self._stop.set()


def wait_for_cleanup(kubectl: str, timeout_s: float) -> dict[str, Any]:
    started = time.monotonic()
    remaining: list[str] = []
    while True:
        proc = subprocess.run(
            [kubectl, "get", "namespaces", "-l", MANAGED_SELECTOR, "-o", "name"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        remaining = [line for line in proc.stdout.split() if line] if proc.returncode == 0 else ["<kubectl failed>"]
        if not remaining or time.monotonic() - started > timeout_s:
            break
        time.sleep(3)
    return {
        "namespaces_left": len(remaining),
        "left": remaining[:20],
        "waited_s": round(time.monotonic() - started, 1),
    }


async def main_async(args: argparse.Namespace) -> int:
    profile = RunProfile(args.profile)
    work = args.work_dir
    work.mkdir(parents=True, exist_ok=True)
    summary = run_demo.DemoSummary(api_url="", case="demo-api", profile=profile.value)
    options = run_demo.DemoOptions(
        api_url=args.api_url, home=args.home, work_dir=work, approve_all=True, case="demo-api",
        plan="approved-oracle", timeout_s=args.timeout, offline_replay=False, verify_fix=False, interactive=False,
    )  # fmt: skip
    out = run_demo._default_print
    client = BugCloneClient(args.api_url, home=args.home)
    sampler = PodSampler(args.kubectl, args.sample_interval) if args.kubectl else None
    sampler_task: asyncio.Task[None] | None = None
    async with client:
        demo = run_demo.Demo(client, options, summary, out)
        try:
            await demo.timed("connect", demo.connect())
            bugged_tar, _ = await demo.timed(
                "prepare demo sources", asyncio.to_thread(demo.prepare_sources, work, args.home)
            )
            prebuilt = rewrite_snapshot(bugged_tar, work / "bugged-prebuilt.tar", service="api", image=args.app_image)
            project = await demo.timed(
                "create project",
                client.create_project(name=f"Cluster {profile.value} {new_id()[-6:]}", profile=profile),
            )
            policy = project.policy.model_copy(update={"max_concurrent_runs": max(args.count, 2)})
            project = await client.update_project(project.id, ProjectPatch(policy=policy), version=project.version)
            source_id = await demo.timed(
                "upload snapshot", demo.upload_source(project.id, prebuilt, summary.bugged_commit)
            )
            case_id = await demo.timed("create case", demo.create_case(project.id, source_id, work))
            analysis = await demo.timed("analyze", demo.analyze(case_id))
            plan_id, approval_id = await demo.timed("choose plan", demo.choose_plan(case_id, analysis))
            await demo.timed("approve plan", demo.review_and_approve(approval_id, "approve plan"))
        except (run_demo.DemoError, BugCloneAPIError, ValueError) as exc:
            out(f"setup failed: {exc}")
            return 2
        if sampler is not None:
            sampler_task = asyncio.create_task(sampler.run())
        out(f"==> submitting {args.count} {profile.value} reproduction runs at once")
        started = time.monotonic()

        async def start() -> RunOut:
            # The case keeps the default run profile; every run asks for the profile explicitly.
            key = f"cluster-run-{new_id()}"
            return await demo.retry_conflict(
                "run start",
                lambda: client.start_run(
                    case_id, plan_id=plan_id, profile=profile, data_mode="synthetic_only", idempotency_key=key
                ),
            )

        handles: list[RunOut | BaseException] = await asyncio.gather(
            *(start() for _ in range(args.count)), return_exceptions=True
        )

        async def follow(handle: RunOut | BaseException) -> dict[str, Any]:
            if isinstance(handle, BaseException):
                return {"id": "", "status": "NOT_STARTED", "verdict": None, "error": str(handle)[:300]}
            try:
                run = await demo.drive_run(handle.id, "reproduce")
            except (run_demo.DemoError, BugCloneAPIError) as exc:
                return {"id": handle.id, "status": "UNKNOWN", "verdict": None, "error": str(exc)[:300]}
            record: dict[str, Any] = {
                "id": run.id,
                "status": run.status.value,
                "verdict": run.verdict.value if run.verdict else None,
                "duration_s": _seconds(run.started_at, run.finished_at),
                "queue_s": _seconds(run.created_at, run.started_at),
                "total_s": _seconds(run.created_at, run.finished_at),
            }
            if run.status != RunStatus.COMPLETED or run.verdict != EXPECTED:
                record["explanation"] = (await demo.explain(run))[:600]
                events = list(await client.list_run_events(run.id, limit=1000))
                record["last_events"] = [
                    {"type": str(e.event_type), "state": str(e.state), "payload": json.dumps(e.payload)[:400]}
                    for e in events[-4:]
                ]
            else:
                report = await client.get_report(run.id)
                record["matched_replays"] = report.verification.matched_replays
                record["total_replays"] = report.verification.total_replays
                record["negative_control"] = report.verification.negative_control
            return record

        runs = list(await asyncio.gather(*(follow(h) for h in handles)))
        wall = time.monotonic() - started
    if sampler is not None and sampler_task is not None:
        sampler.stop()
        await sampler_task
    cleanup = await asyncio.to_thread(wait_for_cleanup, args.kubectl, args.cleanup_timeout) if args.kubectl else None
    result = summarize(runs, sampler.pods if sampler else {}, wall_s=wall, cleanup=cleanup)
    result.update(
        {
            "profile": profile.value,
            "app_image": args.app_image,
            "project_id": project.id,
            "case_id": case_id,
            "plan_id": plan_id,
            "setup_timings_s": summary.timings_s,
            "pod_samples": sampler.samples if sampler else 0,
            "pod_sample_errors": sampler.errors if sampler else 0,
        }
    )
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.summary_json:
        args.summary_json.write_text(text + "\n", encoding="utf-8")
    brief = {k: v for k, v in result.items() if k != "details"}
    print(json.dumps(brief, indent=2, sort_keys=True))
    cleaned = cleanup is None or cleanup["namespaces_left"] == 0
    return 0 if result["completed_with_expected_verdict"] == args.count and cleaned else 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--api-url", required=True)
    p.add_argument("--home", type=Path, required=True, help="BugClone home with the operator token file")
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--profile", choices=[RunProfile.CLUSTER.value, RunProfile.HARDENED.value], default="cluster")
    p.add_argument("--app-image", required=True, help="prebuilt, pinned image of the demo API service")
    p.add_argument("--kubectl", default=shutil.which("kubectl"), help="kubectl for pod sampling (optional)")
    p.add_argument("--sample-interval", type=float, default=2.0)
    p.add_argument("--cleanup-timeout", type=float, default=300.0)
    p.add_argument("--timeout", type=float, default=3600.0)
    p.add_argument("--summary-json", type=Path, default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not 1 <= args.count <= 200:
        print("--count must be 1..200", file=sys.stderr)
        return 2
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
