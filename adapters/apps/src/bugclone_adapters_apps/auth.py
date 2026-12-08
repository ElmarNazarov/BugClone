"""Typed actor-auth declaration (``AppSpec.auth``, contracts 0.9/0.11) from a ``bugclone.app.yaml``.

The adapter SDK converts a manifest into an ``AppSpec`` but keeps the manifest's ``auth`` block only
as a note. App adapters fill ``AppSpec.auth`` from the validated manifest model instead, so the launcher
and the orchestrator mint actor tokens from the typed declaration (no note is parsed):

* ``scheme``, ``header`` and ``issue_command`` are copied from the manifest;
* ``accounts`` lists the synthetic accounts whose credential is ``bearer_token`` (explicit even when
  that is every account, so the launcher checks each of them in the command's output);
* ``token_table`` is inferred statically, read-only: the table the issue command's Python module
  inserts into, when the app's schema DDL creates exactly one such table. Nothing from the snapshot
  is imported or executed. Without an unambiguous match the field stays unset and a note says so.

The SDK's ``auth: ...`` note looks like a key/value credential to the leak gate; it is replaced by a
neutral note that names only the issuing service.
"""

from __future__ import annotations

import re
from typing import Any

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps.snapshot import SnapshotReader
from bugclone_domain.models.app import AppSpec, AuthSpec, TokenIssueCommand

SDK_AUTH_NOTE = re.compile(r"^auth: bearer tokens minted at seed time by service '([a-z][a-z0-9_\-]{0,62})' \(\w+\)$")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,8}$")
_IDENT = r"(?:\"[A-Za-z_][A-Za-z0-9_]{0,62}\"|[A-Za-z_][A-Za-z0-9_]{0,62})"
_QUALIFIED = rf"{_IDENT}(?:\.{_IDENT})?"
_INSERT = re.compile(rf"(?i)\bINSERT\s+INTO\s+({_QUALIFIED})")
_CREATE = re.compile(rf"(?i)\bCREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?({_QUALIFIED})")


def neutral_auth_note(service: str) -> str:
    return f"synthetic actor credentials are minted at seed time by service {service!r} (declared in AppSpec.auth)"


def _bare(name: str) -> str:
    return name.replace('"', "").split(".")[-1].lower()


def _normalized(name: str) -> str:
    return name.replace('"', "")


def _issue_module_sources(reader: SnapshotReader, argv: list[str]) -> list[str]:
    """Text of the Python module an issue command runs (``python -m pkg.mod`` or ``python path.py``)."""
    candidates: list[str] = []
    for index, arg in enumerate(argv):
        if arg == "-m" and index + 1 < len(argv) and _MODULE.fullmatch(argv[index + 1]):
            dotted = argv[index + 1].replace(".", "/")
            candidates += [f"{dotted}.py", f"{dotted}/__main__.py", f"src/{dotted}.py", f"src/{dotted}/__main__.py"]
        elif arg.endswith(".py") and not arg.startswith(("/", "\\")) and ".." not in arg.split("/"):
            candidates.append(arg)
    sources: list[str] = []
    for rel in candidates:
        try:
            text = reader.read_text(rel)
        except AdapterLifecycleError:  # a path the confined reader refuses is simply not a candidate
            text = None
        if text:
            sources.append(text)
    return sources


def infer_token_table(reader: SnapshotReader, manifest: Any, spec: AppSpec) -> str | None:
    """The single schema table the issue command inserts token rows into (``None`` when ambiguous)."""
    command = manifest.auth.issue_command
    if command is None or not spec.schema_sql_path:
        return None
    try:
        ddl = reader.read_text(spec.schema_sql_path) or ""
    except AdapterLifecycleError:
        return None
    declared = {_bare(m.group(1)): _normalized(m.group(1)) for m in _CREATE.finditer(ddl)}
    inserted: set[str] = set()
    for source in _issue_module_sources(reader, [str(a) for a in command.argv]):
        inserted |= {_bare(m.group(1)) for m in _INSERT.finditer(source)}
    matches = sorted(name for name in inserted if name in declared)
    if len(matches) != 1:
        return None
    table = declared[matches[0]]
    return table.split(".", 1)[1] if table.lower().startswith("public.") else table


def auth_spec_from_manifest(reader: SnapshotReader, manifest: Any, spec: AppSpec) -> tuple[AuthSpec | None, list[str]]:
    """``AuthSpec`` for a manifest that mints bearer tokens, plus the notes that explain it."""
    declared = manifest.auth
    if declared.scheme != "bearer" or declared.issue_command is None:
        return None, []
    command = declared.issue_command
    bearer = [
        str(a.id) for a in manifest.synthetic_accounts if getattr(a, "credential", "bearer_token") == "bearer_token"
    ]
    token_table = infer_token_table(reader, manifest, spec)
    notes = [neutral_auth_note(command.service)]
    if token_table is None:
        notes.append(
            "auth token table not inferred (no single schema table written by the issue command); "
            "token rows are not excluded from datasets by name"
        )
    auth = AuthSpec(
        scheme="bearer",
        header=declared.header,
        issue_command=TokenIssueCommand(
            service=command.service,
            argv=[str(a) for a in command.argv],
            output=command.output,
            timeout_s=float(command.timeout_s),
        ),
        accounts=bearer,
        token_table=token_table,
    )
    return auth, notes


def with_auth(reader: SnapshotReader, manifest: Any, spec: AppSpec) -> AppSpec:
    """``spec`` with ``auth`` filled from the manifest (an ``auth`` the SDK already filled is kept).

    The SDK's credential-like auth note is replaced in place by :func:`neutral_auth_note`."""
    auth, notes = auth_spec_from_manifest(reader, manifest, spec)
    if auth is None:
        return spec
    neutral, *extra = notes
    replaced = [neutral if SDK_AUTH_NOTE.fullmatch(n) else n for n in spec.notes]
    data = spec.model_dump(mode="json")
    if spec.auth is None:
        data["auth"] = auth.model_dump(mode="json")
        if neutral not in replaced:
            replaced.append(neutral)
        replaced += [n for n in extra if n not in replaced]
    data["notes"] = replaced
    return AppSpec.model_validate(data)
