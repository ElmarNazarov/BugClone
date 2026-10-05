"""Command line: ``python -m bugclone_api serve|bootstrap`` (also installed as ``bugclone-api``)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from bugclone_api.settings import Settings


def _settings(home: str | None) -> Settings:
    return Settings(home=Path(home)) if home else Settings()


def _cmd_bootstrap(args: argparse.Namespace) -> int:
    from bugclone_api.bootstrap import bootstrap

    result = asyncio.run(bootstrap(_settings(args.home)))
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
