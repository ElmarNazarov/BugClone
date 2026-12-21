# SPDX-License-Identifier: Apache-2.0
"""``bugclone`` entry point (Master spec §10.2, §19.4, §21.8)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from bugclone_cli.commands import capsules, cases, discovery, fixes, platform, projects, runs, system
from bugclone_cli.core import RootGroup
from bugclone_cli.exit_codes import __doc__ as EXIT_CODES_DOC
from bugclone_cli.state import CliState

app = typer.Typer(
    name="bugclone",
    help="BugClone: turn bug reports into verified, portable reproductions.\n\n"
    "Exit codes: 0 ok, 10 defect reproduced, 11 passed where failure expected, 12 different/unknown, "
    "13 infrastructure/config, 14 denied, 15 timeout/cancelled.",
    cls=RootGroup,
    no_args_is_help=True,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@app.callback()
def root(
    ctx: typer.Context,
    api_url: Annotated[
        str | None,
        typer.Option("--api-url", envvar="BUGCLONE_API_URL", help="API base URL (default http://127.0.0.1:7460)."),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="API token. Prefer BUGCLONE_TOKEN or {BUGCLONE_HOME}/token: command-line values are visible "
            "to other local users.",
            show_default=False,
        ),
    ] = None,
    home: Annotated[
        Path | None, typer.Option("--home", envvar="BUGCLONE_HOME", help="State directory (default ~/.bugclone).")
    ] = None,
    json_: Annotated[bool, typer.Option("--json", help="Write stable JSON to stdout.")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="No progress messages on stderr.")] = False,
    http_timeout: Annotated[float, typer.Option("--http-timeout", min=1, help="Per-request timeout (s).")] = 30.0,
    allow_insecure_http: Annotated[
        bool, typer.Option("--allow-insecure-http", help="Allow plain HTTP to a non-loopback API (trusted networks).")
    ] = False,
) -> None:
    ctx.obj = CliState(
        api_url=api_url,
        token=token,
        home_override=home,
        json=json_,
        quiet=quiet,
        http_timeout=http_timeout,
        allow_insecure_http=allow_insecure_http,
    )


system.register(app)
projects.register(app)
cases.register(app)
runs.register(app)
capsules.register(app)
discovery.register(app)
platform.register(app)
fixes.register(app)
app.add_typer(system.profiles_app, name="profiles")
app.add_typer(system.mcp_app, name="mcp")


@app.command("exit-codes", help="Print the exit-code map.")
def exit_codes() -> None:
    typer.echo((EXIT_CODES_DOC or "").strip())


def _utf8_streams() -> None:
    """JSON and reports are UTF-8 regardless of the console code page (Windows defaults to cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None and (getattr(stream, "encoding", "") or "").lower() not in ("utf-8", "utf8"):
            reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    """Console-script entry point."""
    _utf8_streams()
    command = typer.main.get_command(app)
    command.main(prog_name="bugclone")


if __name__ == "__main__":
    main()
