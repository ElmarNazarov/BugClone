# SPDX-License-Identifier: Apache-2.0
"""``python -m bugclone_orchestrator worker|temporal-worker|replay|verify-fix`` (INTERFACES §3).

JSON results go to stdout (``--json``), logs to stderr. Exit codes follow
``bugclone_domain.enums.ExitCode``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from bugclone_domain.enums import ExitCode, RunProfile
from bugclone_domain.errors import BugCloneError
from bugclone_orchestrator.config import OrchestratorConfig
from bugclone_orchestrator.logs import configure_logging, get_logger

log = get_logger("cli")


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n")
        return
    for key in ("status", "verdict", "capsule_verdict", "matches_capsule", "message", "remediation", "reasons"):
        if payload.get(key) not in (None, [], ""):
            sys.stdout.write(f"{key}: {payload[key]}\n")


def _settings(home: str | None) -> Any:
    from bugclone_api.settings import Settings

    return Settings(home=Path(home)) if home else Settings()


async def _check_schema(ctx: Any) -> None:
    from bugclone_api.db.migrate import is_up_to_date
    from bugclone_domain.errors import BackendUnavailableError

    if not await is_up_to_date(ctx.database.engine):
        raise BackendUnavailableError(
            "the BugClone database schema is missing or outdated",
            details={"remediation": "run `python -m bugclone_api bootstrap` (or start the API) first"},
        )


async def _worker(args: argparse.Namespace) -> int:
    from bugclone_orchestrator.context import build_context
    from bugclone_orchestrator.executor import run_worker

    overrides: dict[str, Any] = {}
    if args.concurrency:
        overrides["concurrency"] = args.concurrency
    config = OrchestratorConfig.from_env(**overrides)
    ctx = build_context(_settings(args.home), config=config)
    try:
        await _check_schema(ctx)
        report = await run_worker(ctx, once=args.once)
        if report is not None:
            _emit({"status": "OK", **report.as_dict()}, as_json=True)
        return int(ExitCode.OK)
    finally:
        await ctx.database.dispose()


def cmd_worker(args: argparse.Namespace) -> int:
    try:
        return asyncio.run(_worker(args))
    except BugCloneError as exc:
        _emit(
            {
                "status": "FAILED",
                "error_code": exc.code.value if exc.code else None,
                "message": exc.message,
                "remediation": (exc.details or {}).get("remediation"),
            },
            as_json=True,
        )
        return int(ExitCode.INFRA_OR_CONFIG)
    except KeyboardInterrupt:
        return int(ExitCode.TIMEOUT_OR_CANCELLED)


def cmd_temporal_worker(args: argparse.Namespace) -> int:
    from bugclone_orchestrator.temporal import TASK_QUEUE, temporal_status

    status = temporal_status()
    if not status.available:
        _emit({"backend": "temporal", **status.as_dict()}, as_json=True)
        return int(ExitCode.INFRA_OR_CONFIG)

    async def main() -> int:
        from bugclone_orchestrator.context import build_context
        from bugclone_orchestrator.temporal.worker import run_temporal_worker

        settings = _settings(args.home)
        config = OrchestratorConfig.from_env(**({"concurrency": args.concurrency} if args.concurrency else {}))
        ctx = build_context(settings, config=config)
        try:
            await _check_schema(ctx)
            await run_temporal_worker(
                ctx,
                address=args.address or settings.temporal_address,
                namespace=args.namespace,
                task_queue=args.task_queue or TASK_QUEUE,
            )
        finally:
            await ctx.database.dispose()
        return int(ExitCode.OK)

    try:
        return asyncio.run(main())
    except BugCloneError as exc:
        _emit(
            {
                "backend": "temporal",
                "status": "FAILED",
                "message": exc.message,
                "remediation": (exc.details or {}).get("remediation"),
            },
            as_json=True,
        )
        return int(ExitCode.INFRA_OR_CONFIG)
    except KeyboardInterrupt:
        return int(ExitCode.TIMEOUT_OR_CANCELLED)


def _read_key(path: str | None) -> bytes | None:
    if not path:
        return None
    return Path(path).read_bytes()


def _common_replay_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "repetitions": args.repetitions,
        "profile": RunProfile(args.profile) if args.profile else None,
        "work_dir": Path(args.work_dir) if args.work_dir else None,
        "home": Path(args.home) if args.home else None,
        "timeout_seconds": args.timeout,
        "public_key_pem": _read_key(args.public_key),
        "require_signature": args.require_signature,
        "expected_manifest_hash": args.expected_manifest_hash,
        "allow_dependency_egress": args.allow_dependency_egress,
    }


def cmd_replay(args: argparse.Namespace) -> int:
    from bugclone_orchestrator.replay import replay_capsule

    result = asyncio.run(
        replay_capsule(
            Path(args.capsule),
            source=Path(args.source) if args.source else None,
            device_builds=Path(args.device_builds) if args.device_builds else None,
            **_common_replay_kwargs(args),
        )
    )
    _emit(result.model_dump(mode="json"), as_json=args.json)
    return int(result.exit_code if result.exit_code is not None else ExitCode.DIFFERENT_OR_UNKNOWN)


def cmd_verify_fix(args: argparse.Namespace) -> int:
    from bugclone_orchestrator.replay import verify_fix_capsule

    result = asyncio.run(
        verify_fix_capsule(
            Path(args.capsule),
            source=Path(args.source),
            baseline_source=Path(args.baseline_source) if args.baseline_source else None,
            **_common_replay_kwargs(args),
        )
    )
    _emit(result.model_dump(mode="json"), as_json=args.json)
    return int(result.exit_code if result.exit_code is not None else ExitCode.DIFFERENT_OR_UNKNOWN)


def _replay_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("capsule", help="capsule .bcz file or extracted capsule directory")
    parser.add_argument("--json", action="store_true", help="write the full JSON result to stdout")
    parser.add_argument("--home", help="BugClone home (default: BUGCLONE_HOME or ~/.bugclone)")
    parser.add_argument("--repetitions", type=int, help="oracle repetitions (minimum 3)")
    parser.add_argument("--profile", choices=[p.value for p in RunProfile], help="isolation profile override")
    parser.add_argument("--work-dir", help="scratch directory (a private subdirectory is created and removed)")
    parser.add_argument("--timeout", type=float, help="overall time limit in seconds")
    parser.add_argument("--public-key", help="Ed25519 public key (PEM) to verify the capsule signature")
    parser.add_argument("--require-signature", action="store_true", help="fail unless the signature verifies")
    parser.add_argument("--expected-manifest-hash", help="refuse a capsule whose manifest hash differs")
    parser.add_argument(
        "--allow-dependency-egress",
        action="store_true",
        help="allow network access while building the application image (build step only)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m bugclone_orchestrator", description=__doc__)
    parser.add_argument("--log-level", default=os.environ.get("BUGCLONE_LOG_LEVEL", "INFO"))
    sub = parser.add_subparsers(dest="command", required=True)

    worker = sub.add_parser("worker", help="run the local durable executor")
    worker.add_argument("--home", help="BugClone home (default: BUGCLONE_HOME or ~/.bugclone)")
    worker.add_argument("--once", action="store_true", help="drain available work once, print a JSON report, exit")
    worker.add_argument("--concurrency", type=int, help="concurrent runs (default 2)")
    worker.set_defaults(func=cmd_worker)

    temporal = sub.add_parser("temporal-worker", help="run the Temporal worker (Linux only)")
    temporal.add_argument("--home", help="BugClone home")
    temporal.add_argument("--address", help="Temporal frontend address (default BUGCLONE_TEMPORAL_ADDRESS)")
    temporal.add_argument("--namespace", default=os.environ.get("BUGCLONE_TEMPORAL_NAMESPACE", "default"))
    temporal.add_argument("--task-queue", default=os.environ.get("BUGCLONE_TEMPORAL_TASK_QUEUE"))
    temporal.add_argument("--concurrency", type=int)
    temporal.set_defaults(func=cmd_temporal_worker)

    replay = sub.add_parser("replay", help="replay a capsule locally (no API, no LLM)")
    _replay_options(replay)
    replay.add_argument("--source", help="checkout of the capsule's source (for SOURCE_REFERENCE capsules)")
    replay.add_argument(
        "--device-builds",
        help="device capsules: directory holding the pinned case and control builds "
        "(default: BUGCLONE_ORCHESTRATOR_DEVICE_BUILDS_DIR or {home}/device-builds)",
    )
    replay.set_defaults(func=cmd_replay)

    fix = sub.add_parser("verify-fix", help="check a patched source against a capsule")
    _replay_options(fix)
    fix.add_argument("--source", required=True, help="patched source directory")
    fix.add_argument("--baseline-source", help="bugged source directory (default: from the capsule or snapshots)")
    fix.set_defaults(func=cmd_verify_fix)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    try:
        return int(args.func(args))
    except FileNotFoundError as exc:
        _emit({"status": "FAILED", "message": f"file not found: {exc.filename}"}, as_json=True)
        return int(ExitCode.INFRA_OR_CONFIG)


__all__ = ["build_parser", "main"]
