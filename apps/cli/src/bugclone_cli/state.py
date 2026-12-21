# SPDX-License-Identifier: Apache-2.0
"""Per-invocation CLI state, output helpers and error reporting.

Output contract (Master spec §10.2): with ``--json`` the result is written to stdout as stable JSON
(sorted keys); progress and diagnostics always go to stderr. Credentials are never printed.
"""

from __future__ import annotations

import enum
import json
import os
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, NoReturn, TypeVar

import anyio
import typer
import yaml
from pydantic import BaseModel, ValidationError

from bugclone_cli.exit_codes import exit_code_for_error, remediation_for_error
from bugclone_domain.enums import ExitCode
from bugclone_domain.errors import BugCloneError
from bugclone_sdk import BugCloneClient
from bugclone_sdk.config import bugclone_home
from bugclone_sdk.errors import BugCloneAPIError

T = TypeVar("T")


class CliError(Exception):
    """A local failure with an explicit exit code and remediation (never a fake success)."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: ExitCode,
        remediation: str | None = None,
        code: str = "CLI",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.remediation = remediation
        self.code = code
        self.details = details or {}


@dataclass
class CliState:
    api_url: str | None = None
    token: str | None = None
    home_override: Path | None = None
    json: bool = False
    quiet: bool = False
    http_timeout: float = 30.0
    allow_insecure_http: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def home(self) -> Path:
        return bugclone_home(self.home_override)

    def client(self) -> BugCloneClient:
        return BugCloneClient(
            self.api_url,
            self.token,
            home=self.home,
            timeout=self.http_timeout,
            allow_insecure_http=self.allow_insecure_http or None,
        )

    def call(self, fn: Callable[[BugCloneClient], Awaitable[T]]) -> T:
        """Run ``fn`` with a fresh async client on a private event loop."""

        async def runner() -> T:
            async with self.client() as client:
                return await fn(client)

        return anyio.run(runner)

    # ------------------------------------------------------------------------------------- output
    def emit(self, value: Any, *, human: Callable[[Any], None] | None = None) -> None:
        """Write a command result: JSON on stdout with ``--json``, else a human rendering."""
        data = jsonable(value)
        if self.json:
            typer.echo(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False))
        elif human is not None:
            human(value)
        else:
            render_human(data)

    def emit_line(self, value: Any, text: str) -> None:
        """Streaming output: one compact JSON document per line (``--json``) or a text line."""
        if self.json:
            typer.echo(json.dumps(jsonable(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        else:
            typer.echo(text)

    def progress(self, message: str) -> None:
        if not self.quiet:
            typer.echo(message, err=True)

    def warn(self, message: str) -> None:
        typer.echo(f"warning: {message}", err=True)

    def report_error(self, exc: BaseException) -> int:
        """Print an error (stderr; JSON envelope on stdout with ``--json``) and return its exit code."""
        code = exc.exit_code if isinstance(exc, CliError) else exit_code_for_error(exc)
        remediation = exc.remediation if isinstance(exc, CliError) else remediation_for_error(exc)
        message, error_code, request_id, details = describe_error(exc)
        line = f"error: {message}"
        if error_code:
            line += f" [{error_code}]"
        if request_id:
            line += f" (request {request_id})"
        typer.echo(line, err=True)
        if remediation:
            typer.echo(f"hint: {remediation}", err=True)
        if self.json:
            envelope = {
                "error": {
                    "code": error_code or "ERROR",
                    "message": message,
                    "request_id": request_id,
                    "details": details,
                    "remediation": remediation,
                    "exit_code": int(code),
                }
            }
            typer.echo(json.dumps(jsonable(envelope), indent=2, sort_keys=True, ensure_ascii=False))
        return int(code)


def describe_error(exc: BaseException) -> tuple[str, str | None, str | None, dict[str, Any]]:
    if isinstance(exc, CliError):
        return exc.message, exc.code, None, dict(exc.details)
    if isinstance(exc, BugCloneAPIError):
        return exc.message, exc.raw_code or (exc.code.value if exc.code else None), exc.request_id, dict(exc.details)
    if isinstance(exc, BugCloneError):
        return str(exc.message), exc.code.value if exc.code else None, None, dict(exc.details or {})
    if isinstance(exc, ValidationError):
        problems = [
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False)[:5]
        ]
        return f"invalid {exc.title}: " + "; ".join(problems), "VALIDATION_FAILED", None, {}
    if isinstance(exc, TimeoutError):
        return "timed out waiting for the operation to finish", "TIMEOUT", None, {}
    if isinstance(exc, OSError):
        target = f": {exc.filename}" if exc.filename else ""
        return f"{exc.strerror or type(exc).__name__}{target}", "OS_ERROR", None, {}
    return f"{type(exc).__name__}: {exc}", "INTERNAL", None, {}


def get_state(ctx: typer.Context, json_flag: bool = False) -> CliState:
    """The root state; a per-command ``--json`` flag switches it to JSON output."""
    root = ctx.find_root()
    state = root.obj if isinstance(root.obj, CliState) else None
    if state is None:
        state = CliState()
        root.obj = state
    if json_flag:
        state.json = True
    return state


def finish(code: int | ExitCode) -> None:
    """Exit with ``code`` unless it is success."""
    if int(code) != 0:
        raise typer.Exit(int(code))


def fail(
    message: str,
    *,
    exit_code: ExitCode,
    remediation: str | None = None,
    code: str = "CLI",
    details: dict[str, Any] | None = None,
) -> NoReturn:
    raise CliError(message, exit_code=exit_code, remediation=remediation, code=code, details=details)


def jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in value]
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _compact(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _compact(v) for k, v in data.items() if v not in (None, [], {}, "")}
    if isinstance(data, list):
        return [_compact(v) for v in data]
    return data


def render_human(data: Any) -> None:
    """Readable YAML-like rendering for humans (empty fields hidden)."""
    if data is None:
        return
    if isinstance(data, str):
        typer.echo(data)
        return
    text = yaml.safe_dump(_compact(data), sort_keys=False, allow_unicode=True, default_flow_style=False, width=100)
    typer.echo(text.rstrip("\n"))


def print_table(rows: Iterable[Mapping[str, Any]], columns: Sequence[str], *, empty: str = "(none)") -> None:
    materialized = [{c: _cell(r.get(c)) for c in columns} for r in rows]
    if not materialized:
        typer.echo(empty)
        return
    widths = {c: min(48, max(len(c), *(len(r[c]) for r in materialized))) for c in columns}
    typer.echo("  ".join(c.upper().ljust(widths[c]) for c in columns).rstrip())
    for row in materialized:
        typer.echo("  ".join(_clip(row[c], widths[c]).ljust(widths[c]) for c in columns).rstrip())


def _cell(value: Any) -> str:
    value = jsonable(value)
    if value is None:
        return "-"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return str(value)


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "~"


def page_table(columns: Sequence[str]) -> Callable[[Any], None]:
    """Human renderer for ``Page``/list results."""

    def render(value: Any) -> None:
        data = jsonable(value)
        items = data.get("items", []) if isinstance(data, dict) else data
        print_table(items, columns)
        if isinstance(data, dict) and data.get("next_cursor"):
            typer.echo(f"(more: --cursor {data['next_cursor']})", err=True)

    return render


def is_interactive() -> bool:
    """True only for a human at a terminal (not CI, not a pipe)."""
    if os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}:
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False
