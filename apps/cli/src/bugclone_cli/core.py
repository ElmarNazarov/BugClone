# SPDX-License-Identifier: Apache-2.0
"""Typer plumbing: root group with exit-code mapping, default-subcommand groups, shared options."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Annotated, Any

import typer
from typer.core import TyperGroup

from bugclone_cli.exit_codes import Expect
from bugclone_cli.state import CliState
from bugclone_domain.enums import ExitCode

#: ``--json`` accepted on every command (and globally before the command).
JsonFlag = Annotated[bool, typer.Option("--json", help="Write stable JSON to stdout; diagnostics go to stderr.")]
ExpectOpt = Annotated[
    Expect | None,
    typer.Option("--expect", help="Treat this outcome as success (exit 0) for CI; the JSON result is unchanged."),
]
LimitOpt = Annotated[int | None, typer.Option("--limit", min=1, max=100, help="Page size (1-100).")]
CursorOpt = Annotated[str | None, typer.Option("--cursor", help="Continue from a previous page.")]
AllOpt = Annotated[bool, typer.Option("--all", help="Follow cursors and return every item.")]


class RootGroup(TyperGroup):
    """Maps every failure to the documented exit codes instead of tracebacks or click's code 2."""

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except (typer.Exit, typer.Abort, typer.TyperException):
            raise
        except Exception as exc:
            state = ctx.obj if isinstance(ctx.obj, CliState) else CliState()
            raise typer.Exit(state.report_error(exc)) from None

    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        try:
            rv = super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                windows_expand_args=windows_expand_args,
                **extra,
            )
            code = rv if isinstance(rv, int) else 0
        except typer.TyperException as exc:  # usage errors (click's exit code 2) are configuration errors
            show = getattr(exc, "show", None)
            if callable(show):
                show()
            else:
                typer.echo(f"error: {exc.message}", err=True)
            code = 0 if type(exc).__name__ == "NoArgsIsHelpError" else int(ExitCode.INFRA_OR_CONFIG)
        except typer.Abort:
            typer.echo("aborted", err=True)
            code = int(ExitCode.TIMEOUT_OR_CANCELLED)
        if code == 130:  # Ctrl+C
            code = int(ExitCode.TIMEOUT_OR_CANCELLED)
        if standalone_mode:
            sys.exit(code)
        return code


def default_group(default: str) -> type[TyperGroup]:
    """A group that runs ``default`` when the first argument is not a subcommand
    (``bugclone run <case-id>`` == ``bugclone run start <case-id>``)."""

    class DefaultGroup(TyperGroup):
        default_command = default

        def resolve_command(self, ctx: Any, args: list[str]) -> Any:
            if args and args[0] not in self.commands and not args[0].startswith("-"):
                args.insert(0, self.default_command)
            return super().resolve_command(ctx, args)

    DefaultGroup.__name__ = f"DefaultGroup_{default}"
    return DefaultGroup


def sub_app(help_text: str, *, default: str | None = None) -> typer.Typer:
    return typer.Typer(
        help=help_text,
        no_args_is_help=True,
        rich_markup_mode=None,
        pretty_exceptions_enable=False,
        add_completion=False,
        cls=default_group(default) if default else TyperGroup,
    )
