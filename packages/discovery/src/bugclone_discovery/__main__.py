# SPDX-License-Identifier: Apache-2.0
"""Command line: ``python -m bugclone_discovery model|bench|schedules`` (also ``bugclone-discovery``).

* ``model <app-dir>``: the capability model discovery builds from an approved app snapshot.
* ``bench <app-dir> --truth <ground-truth.json>``: one benchmark campaign scored against planted defects,
  either in the local Docker sandbox (default) or, for ``warehouse-crm``, on the in-process replica.
* ``schedules tick``: start campaigns for approved schedules that are due (BugClone home database).

Exit codes: 0 success, 1 benchmark gate missed, 2 usage / validation error, 3 backend unavailable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from bugclone_domain.errors import BackendUnavailableError, BugCloneError, UnsupportedError

REPLICAS = ("warehouse-crm",)


def _emit(data: Any) -> None:
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


def _cmd_model(args: argparse.Namespace) -> int:
    from bugclone_discovery.appmodel import load_app

    app = load_app(Path(args.app))
    model = app.model
    _emit(
        {
            "name": model.name,
            "revision": app.revision,
            "auth_scheme": model.auth_scheme,
            "roles": model.roles,
            "accounts": [{"id": a.id, "role": a.role} for a in model.accounts],
            "operations": [
                {
                    "operation_id": op.operation_id,
                    "method": op.method,
                    "path": op.path,
                    "secured": op.secured,
                    "produces": op.produces,
                    "consumes": list(op.consumes()),
                }
                for op in model.operations.values()
            ],
            "tables": sorted(model.tables),
            "invariants": [
                {"id": i.invariant_id, "version": i.version, "review_status": i.review_status.value}
                for i in app.declared_invariants
            ],
            "unresolved": model.unresolved,
            "notes": app.notes,
        }
    )
    return 0


def _sandbox_factory(args: argparse.Namespace, demo_name: str) -> Any:
    if args.inprocess:
        if demo_name not in REPLICAS:
            raise UnsupportedError(
                f"no in-process replica exists for {demo_name}",
                details={"remediation": "run the benchmark in the Docker sandbox (omit --inprocess)"},
            )
        from bugclone_discovery.replicas import WarehouseReplica
        from bugclone_discovery.testing import InProcessSandbox

        return lambda app, campaign_id: InProcessSandbox(WarehouseReplica(app))
    from bugclone_discovery.bench import docker_sandbox_factory
    from bugclone_domain.models.policy import ProjectPolicy

    try:
        from bugclone_runner.docker_runner import DockerRunner
    except ImportError as exc:  # pragma: no cover - the runner is a declared dependency
        raise BackendUnavailableError("bugclone-runner is not installed") from exc
    from bugclone_api.settings import Settings

    home = Path(args.home) if args.home else Settings().home
    runner = DockerRunner(home=home, executor_id=args.executor_id, runner_image=args.runner_image)
    return docker_sandbox_factory(runner, policy=ProjectPolicy(), allow_build_egress=args.allow_build_egress)


def _cmd_bench(args: argparse.Namespace) -> int:
    from bugclone_discovery.appmodel import load_app
    from bugclone_discovery.bench import GroundTruth, bench_spec, run_bench

    app = load_app(Path(args.app))
    truth = GroundTruth.load(Path(args.truth))
    spec = bench_spec(app, seed=args.seed)
    report = asyncio.run(
        run_bench(Path(args.app), truth, sandbox_factory=_sandbox_factory(args, app.manifest.name), spec=spec)
    )
    summary = report.summary()
    _emit(summary)
    score = report.score
    precision_ok = score.precision is not None and score.precision >= args.min_precision
    return 0 if precision_ok and score.recall >= args.min_recall else 1


def _cmd_schedules_tick(args: argparse.Namespace) -> int:
    from bugclone_api.db import Database
    from bugclone_api.services import discovery as svc
    from bugclone_api.settings import Settings

    settings = Settings(home=Path(args.home)) if args.home else Settings()

    async def tick() -> list[str]:
        database = Database(settings.resolved_database_url())
        try:
            async with database.transaction() as session:
                created = await svc.fire_due_schedules(session, approval_ttl_seconds=settings.approval_ttl_seconds)
                return [c.id for c in created]
        finally:
            await database.dispose()

    _emit({"started_campaigns": asyncio.run(tick())})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugclone-discovery", description="BugClone autonomous discovery")
    sub = parser.add_subparsers(dest="command", required=True)
    model = sub.add_parser("model", help="print the capability model of an app snapshot")
    model.add_argument("app", help="directory with bugclone.app.yaml")
    model.set_defaults(func=_cmd_model)

    bench = sub.add_parser("bench", help="run one benchmark campaign and score it against ground truth")
    bench.add_argument("app", help="demo directory with bugclone.app.yaml")
    bench.add_argument("--truth", required=True, help="ground-truth JSON of the planted defects")
    bench.add_argument("--seed", type=int, default=20260420)
    bench.add_argument("--inprocess", action="store_true", help="use the in-process replica (warehouse-crm only)")
    bench.add_argument("--home", default=None, help="BugClone home for the Docker runner (default BUGCLONE_HOME)")
    bench.add_argument("--executor-id", default="discovery-bench", help="label of the sandbox resources")
    bench.add_argument("--runner-image", default="bugclone/runner:dev")
    bench.add_argument(
        "--allow-build-egress",
        action="store_true",
        help="let the image build download pinned dependencies (equivalent to an ENABLE_DEPENDENCY_EGRESS approval)",
    )
    bench.add_argument("--min-precision", type=float, default=1.0)
    bench.add_argument("--min-recall", type=float, default=1.0)
    bench.set_defaults(func=_cmd_bench)

    schedules = sub.add_parser("schedules", help="campaign schedules")
    sched_sub = schedules.add_subparsers(dest="schedules_command", required=True)
    tick = sched_sub.add_parser("tick", help="start campaigns for approved schedules that are due")
    tick.add_argument("--home", default=None, help="BugClone home directory (default BUGCLONE_HOME)")
    tick.set_defaults(func=_cmd_schedules_tick)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except BackendUnavailableError as exc:
        sys.stderr.write(f"{exc.code}: {exc.message} {json.dumps(exc.details or {}, default=str)}\n")
        return 3
    except BugCloneError as exc:
        sys.stderr.write(f"{exc.code}: {exc.message} {json.dumps(exc.details or {}, default=str)}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
