# SPDX-License-Identifier: Apache-2.0
"""Command line (also installed as ``bugclone-api``)::

python -m bugclone_api serve | bootstrap
python -m bugclone_api operator-token --from-env VAR [--name N] [--days D]   # register a Helm Secret token
python -m bugclone_api retention [--project ID] [--dry-run]        # retention job (cron-able)
python -m bugclone_api verify-audit-export FILE                    # offline audit export check
python -m bugclone_api backup --home H --out FILE [--exclude-restricted]   # consistent home backup
python -m bugclone_api restore --from FILE --home NEW [--database-url URL]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

from bugclone_api.settings import Settings


def _settings(home: str | None) -> Settings:
    return Settings(home=Path(home)) if home else Settings()


def _cmd_bootstrap(args: argparse.Namespace) -> int:
    from bugclone_api.bootstrap import bootstrap

    result = asyncio.run(bootstrap(_settings(args.home)))
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_operator_token(args: argparse.Namespace) -> int:
    import os

    from bugclone_api.bootstrap import register_operator_token
    from bugclone_domain.errors import BugCloneError

    value = os.environ.get(args.from_env, "")
    if not value.strip():
        sys.stdout.write(json.dumps({"status": "skipped", "reason": f"{args.from_env} is not set"}) + "\n")
        return 0
    try:
        result = asyncio.run(register_operator_token(_settings(args.home), value, name=args.name, ttl_days=args.days))
    except BugCloneError as exc:
        # The message never contains the value.
        sys.stderr.write(f"operator token not registered: {exc.message}\n")
        return 2
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from bugclone_api.app import create_app

    settings = _settings(args.home)
    host = args.host or settings.host
    port = args.port if args.port is not None else settings.port
    app = create_app(settings)
    uvicorn.run(app, host=host, port=port, log_level=args.log_level, proxy_headers=False, server_header=False)
    return 0


async def _retention(settings: Settings, *, project_id: str | None, dry_run: bool) -> dict[str, Any]:
    from bugclone_api.db import Database
    from bugclone_api.db.migrate import is_up_to_date
    from bugclone_api.ports import load_default_ports
    from bugclone_api.services import retention
    from bugclone_domain.models.policy import RetentionPolicy

    db = Database(settings.resolved_database_url())
    try:
        if not await is_up_to_date(db.engine):
            raise RuntimeError("the metadata schema is not at the head revision; run 'bootstrap' first")
        ports = load_default_ports(settings)
        if project_id is None:
            async with db.transaction() as session:
                project_ids = await retention.active_project_ids(session)
        else:
            project_ids = [project_id]
        results: list[dict[str, Any]] = []
        for pid in project_ids:
            async with db.transaction() as session:
                out = await retention.run_retention(session, project_id=pid, ports=ports, actor=None, dry_run=dry_run)
            results.append(out.model_dump(mode="json"))
        pruned: dict[str, int] = {}
        if not dry_run:
            async with db.transaction() as session:
                pruned = await retention.prune_global(
                    session,
                    idempotency_ttl=timedelta(hours=settings.idempotency_ttl_hours),
                    metadata_days=RetentionPolicy().metadata_days,
                )
        return {"projects": results, "global": pruned}
    finally:
        await db.dispose()


def _cmd_retention(args: argparse.Namespace) -> int:
    from bugclone_domain.errors import NotFoundError

    try:
        report = asyncio.run(_retention(_settings(args.home), project_id=args.project, dry_run=args.dry_run))
    except NotFoundError:
        sys.stderr.write("project not found or deleted\n")
        return 2
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_verify_audit_export(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from bugclone_api.services.audit import verify_export

    try:
        data = Path(args.file).read_bytes()
    except OSError as exc:
        sys.stderr.write(f"cannot read the export: {type(exc).__name__}\n")
        return 2
    result = verify_export(data)
    sys.stdout.write(json.dumps(asdict(result), indent=2, sort_keys=True) + "\n")
    return 0 if result.ok else 1


def _cmd_backup(args: argparse.Namespace) -> int:
    from bugclone_api.backup import create_backup, report_dict
    from bugclone_domain.errors import BugCloneError

    try:
        report = create_backup(_settings(args.home), Path(args.out), include_restricted=not args.exclude_restricted)
    except BugCloneError as exc:
        sys.stderr.write(f"backup failed: {exc.message} {json.dumps(exc.details, sort_keys=True)}\n")
        return 2
    sys.stdout.write(json.dumps(report_dict(report), indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    from bugclone_api.backup import report_dict, restore_backup
    from bugclone_domain.errors import BugCloneError

    try:
        report = restore_backup(Path(args.source), Path(args.home), database_url=args.database_url)
    except BugCloneError as exc:
        sys.stderr.write(f"restore failed: {exc.message} {json.dumps(exc.details, sort_keys=True)}\n")
        return 2
    sys.stdout.write(json.dumps(report_dict(report), indent=2, sort_keys=True) + "\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugclone-api", description="BugClone control-plane API")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the HTTP API (uvicorn)")
    serve.add_argument("--host", default=None, help="bind address (default BUGCLONE_HOST or 127.0.0.1)")
    serve.add_argument("--port", type=int, default=None, help="port (default BUGCLONE_PORT or 7460)")
    serve.add_argument("--home", default=None, help="BugClone home directory (default BUGCLONE_HOME)")
    serve.add_argument("--log-level", default="info", choices=["critical", "error", "warning", "info", "debug"])
    serve.set_defaults(func=_cmd_serve)
    boot = sub.add_parser("bootstrap", help="create the home layout, migrate the DB and write the owner token")
    boot.add_argument("--home", default=None, help="BugClone home directory (default BUGCLONE_HOME)")
    boot.set_defaults(func=_cmd_bootstrap)
    optok = sub.add_parser(
        "operator-token", help="register an operator token supplied through an environment variable (Helm Secret)"
    )
    optok.add_argument("--home", default=None, help="BugClone home directory (default BUGCLONE_HOME)")
    optok.add_argument("--from-env", required=True, help="name of the environment variable holding the token")
    optok.add_argument("--name", default="initial-operator", help="token name shown in GET /tokens")
    optok.add_argument("--days", type=int, default=30, help="lifetime in days (1..365)")
    optok.set_defaults(func=_cmd_operator_token)
    keep = sub.add_parser("retention", help="apply the retention policy of every active project (or one)")
    keep.add_argument("--home", default=None, help="BugClone home directory (default BUGCLONE_HOME)")
    keep.add_argument("--project", default=None, help="only this project id")
    keep.add_argument("--dry-run", action="store_true", help="report what would be deleted; delete nothing")
    keep.set_defaults(func=_cmd_retention)
    verify = sub.add_parser("verify-audit-export", help="verify a JSONL audit export offline (hash chain)")
    verify.add_argument("file", help="path of the exported .jsonl file")
    verify.set_defaults(func=_cmd_verify_audit_export)
    backup = sub.add_parser("backup", help="write a consistent backup (metadata DB snapshot, CAS, keys)")
    backup.add_argument("--home", default=None, help="BugClone home directory (default BUGCLONE_HOME)")
    backup.add_argument("--out", required=True, help="new backup file (never overwritten)")
    backup.add_argument(
        "--exclude-restricted",
        action="store_true",
        help="leave raw/restricted objects (PROJECT_RESTRICTED, SECRET_REF, quarantine) out of the archive",
    )
    backup.set_defaults(func=_cmd_backup)
    restore = sub.add_parser("restore", help="restore a backup into a new, empty home (verifies every hash)")
    restore.add_argument("--from", dest="source", required=True, help="backup file")
    restore.add_argument("--home", required=True, help="new, empty BugClone home directory")
    restore.add_argument(
        "--database-url", default=None, help="target database (required for PostgreSQL backups; must be empty)"
    )
    restore.set_defaults(func=_cmd_restore)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
