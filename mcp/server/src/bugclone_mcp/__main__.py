# SPDX-License-Identifier: Apache-2.0
"""``python -m bugclone_mcp`` entry point.

* ``serve --transport stdio`` - local server for MCP hosts that spawn a process (token from
  ``BUGCLONE_TOKEN`` or ``{BUGCLONE_HOME}/token``; stdout carries only protocol messages).
* ``serve --transport streamable-http`` (alias ``http``) - ``/mcp`` on 127.0.0.1:7462 by default; every request
  must carry the caller's bearer token.
* ``schema`` - print the tool/resource/prompt contract as JSON (for snapshots and reviews).
* ``version``.

Tokens are never accepted as command-line arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import replace

import anyio

from bugclone_domain.enums import ExitCode
from bugclone_domain.errors import BugCloneError, ValidationFailedError
from bugclone_domain.version import TOOL_VERSION
from bugclone_mcp import logs
from bugclone_mcp.backend import Backend
from bugclone_mcp.config import DEFAULT_HTTP_HOST, DEFAULT_HTTP_PORT, ServerConfig, normalize_origin


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugclone-mcp", description="BugClone MCP server")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "streamable-http", "http"], default="stdio")
    serve.add_argument("--host", default=DEFAULT_HTTP_HOST, help="HTTP bind address (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP port (default 7462)")
    serve.add_argument("--home", default=None, help="BugClone home (default BUGCLONE_HOME or ~/.bugclone)")
    serve.add_argument("--allowed-origin", action="append", default=[], help="extra allowed Origin (repeatable)")
    serve.add_argument("--allowed-host", action="append", default=[], help="extra allowed Host header (repeatable)")
    serve.add_argument("--public-url", default=None, help="public origin when served behind a TLS proxy")
    serve.add_argument("--max-body-bytes", type=int, default=None, help="maximum HTTP request body size")
    serve.add_argument("--max-output-bytes", type=int, default=None, help="maximum structured tool output size")
    serve.add_argument("--stateless", action="store_true", help="stateless Streamable HTTP (no sessions)")
    serve.add_argument("--json-response", action="store_true", help="answer POSTs with JSON instead of SSE")
    serve.add_argument("--tls-certfile", default=None)
    serve.add_argument("--tls-keyfile", default=None)
    serve.add_argument("--log-level", default=None, choices=["debug", "info", "warning", "error"])

    sub.add_parser("schema", help="print the tool/resource/prompt contract as JSON")
    sub.add_parser("version", help="print the version")
    return parser


def _config(args: argparse.Namespace) -> ServerConfig:
    config = ServerConfig.from_env(home=args.home)
    if args.max_output_bytes is not None:
        if args.max_output_bytes < 1024:
            raise ValidationFailedError("--max-output-bytes must be >= 1024")
        config = replace(config, limits=replace(config.limits, max_output_bytes=args.max_output_bytes))
    if not 1 <= args.port <= 65535:
        raise ValidationFailedError("--port must be between 1 and 65535")
    if bool(args.tls_certfile) != bool(args.tls_keyfile):
        raise ValidationFailedError("--tls-certfile and --tls-keyfile must be given together")
    changes: dict[str, object] = {
        "host": args.host,
        "port": args.port,
        "allowed_origins": tuple(config.http.allowed_origins) + tuple(normalize_origin(o) for o in args.allowed_origin),
        "allowed_hosts": tuple(config.http.allowed_hosts) + tuple(args.allowed_host),
        "stateless": bool(args.stateless),
        "json_response": bool(args.json_response),
        "tls_certfile": args.tls_certfile,
        "tls_keyfile": args.tls_keyfile,
    }
    if args.public_url:
        normalize_origin(args.public_url)
        changes["public_url"] = args.public_url
    if args.max_body_bytes is not None:
        if args.max_body_bytes < 4096:
            raise ValidationFailedError("--max-body-bytes must be >= 4096")
        changes["max_body_bytes"] = args.max_body_bytes
    return config.with_http(**changes)


def _schema() -> dict[str, object]:
    from bugclone_mcp import prompts, resources
    from bugclone_mcp.schemas import TOOL_CONTRACT_VERSION
    from bugclone_mcp.tools import TOOLS

    return {
        "server": "bugclone",
        "version": TOOL_VERSION,
        "tool_contract": TOOL_CONTRACT_VERSION,
        "tools": [t.definition().model_dump(mode="json", by_alias=True, exclude_none=True) for t in TOOLS],
        "resources": [r.model_dump(mode="json", by_alias=True, exclude_none=True) for r in resources.list_resources()],
        "resource_templates": [
            r.model_dump(mode="json", by_alias=True, exclude_none=True) for r in resources.list_templates()
        ],
        "prompts": [p.model_dump(mode="json", by_alias=True, exclude_none=True) for p in prompts.list_prompts()],
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "version":
        print(TOOL_VERSION)
        return int(ExitCode.OK)
    if args.command == "schema":
        json.dump(_schema(), sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return int(ExitCode.OK)

    transport = "streamable-http" if args.transport == "http" else args.transport
    logs.configure(args.log_level or ("warning" if transport == "stdio" else "info"))
    try:
        config = _config(args)
        backend = Backend(config)
    except BugCloneError as exc:
        sys.stderr.write(f"bugclone-mcp: {exc.message}\n")
        return int(ExitCode.INFRA_OR_CONFIG)
    try:
        if transport == "stdio":
            from bugclone_mcp.server import serve_stdio

            anyio.run(serve_stdio, backend, config.local_token())
        else:
            from bugclone_mcp.http_transport import serve_http

            anyio.run(serve_http, backend, config.http, args.log_level or "info")
    except KeyboardInterrupt:
        return int(ExitCode.OK)
    return int(ExitCode.OK)


if __name__ == "__main__":
    sys.exit(main())
