# SPDX-License-Identifier: Apache-2.0
"""Synthetic actor authentication: the app's seed-time token-issue command and an in-memory vault.

The app's typed actor-auth declaration (``AppSpec.auth`` / ``LaunchManifest.auth``, contracts 0.9 and
0.11) names a trusted ``issue_command`` that runs inside a named service after the fixture is loaded
and prints ``{"<account id>": "<token>"}``. The launcher runs it, keeps the tokens in memory only (never
on disk, in receipts, specs, logs or exceptions) and injects ``<header>: Bearer <token>`` for the
``actor`` of each HTTP request (and UI action).

:class:`AuthDeclaration` is the launcher's normalized view of that declaration. It is built from the
domain ``AuthSpec`` (preferred: :meth:`AuthDeclaration.from_app_spec`, or a ``LaunchManifest``), and -
as a fallback for snapshots whose ``AppSpec`` predates 0.9 - from the adapter-SDK model of
``bugclone.app.yaml`` (:meth:`AuthDeclaration.from_snapshot`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from bugclone_domain.errors import ValidationFailedError
from bugclone_runner.context import ActorCredential

ACCOUNT_PATTERN = re.compile(r"^[a-z][a-z0-9_\-]{0,31}$")
_TOKEN_PATTERN = re.compile(r"^[\x21-\x7e]{8,8192}$")
_HEADER_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9\-]{0,63}$")
MAX_TOKEN_OUTPUT = 1024 * 1024


class AuthDeclaration(BaseModel):
    """How the sandbox app mints test credentials for its synthetic accounts (local contract)."""

    scheme: Literal["none", "bearer"] = "none"
    header: str = Field(default="Authorization", pattern=_HEADER_PATTERN.pattern)
    service: str | None = None
    argv: list[str] = Field(default_factory=list)
    output: Literal["json_account_token_map"] = "json_account_token_map"
    timeout_s: float = Field(default=60.0, gt=0, le=600)
    accounts: list[str] = Field(
        default_factory=list, description="Accounts that must receive a token (empty = accept every valid account)"
    )
    env: dict[str, str] = Field(
        default_factory=dict, description="Non-secret literal flags set for the issue command only"
    )
    token_table: str | None = Field(default=None, description="Table the issue command writes token rows to")

    @property
    def issues_tokens(self) -> bool:
        return self.scheme == "bearer" and self.service is not None and bool(self.argv)

    @classmethod
    def coerce(cls, value: Any) -> AuthDeclaration:
        """Accept an :class:`AuthDeclaration`, a domain ``AppSpec``/``LaunchManifest``/``AuthSpec``, an
        adapter-SDK ``AppManifest`` or ``AuthSpec``, ``None`` (no auth) or a mapping."""
        if value is None:
            return cls()
        if isinstance(value, AuthDeclaration):
            return value
        if hasattr(value, "auth") and hasattr(value, "synthetic_accounts"):
            accounts = getattr(value, "synthetic_accounts", None) or []
            if all(isinstance(a, str) for a in accounts):
                return cls.from_app_spec(value)
            return cls.from_manifest(value)
        if hasattr(value, "auth") and hasattr(value, "services"):
            return cls.from_launch_manifest(value)
        if hasattr(value, "issue_command") and hasattr(value, "scheme"):
            return cls._from_auth_spec(value, accounts=getattr(value, "accounts", None) or [])
        if isinstance(value, Mapping):
            return cls.model_validate(dict(value))
        raise ValidationFailedError("unsupported auth declaration")

    @classmethod
    def _from_auth_spec(cls, auth: Any, *, accounts: Iterable[str]) -> AuthDeclaration:
        if auth is None:
            return cls()
        issue = getattr(auth, "issue_command", None)
        env = getattr(issue, "env", None) or {}
        return cls(
            scheme=str(getattr(auth, "scheme", "none")),
            header=str(getattr(auth, "header", "Authorization")),
            service=None if issue is None else str(issue.service),
            argv=[] if issue is None else [str(a) for a in issue.argv],
            output="json_account_token_map",
            timeout_s=60.0 if issue is None else float(issue.timeout_s),
            accounts=list(accounts),
            env={str(k): str(v) for k, v in dict(env).items()},
            token_table=getattr(auth, "token_table", None),
        )

    @classmethod
    def from_auth_spec(cls, auth: Any, *, accounts: Iterable[str]) -> AuthDeclaration:
        """From a domain ``AuthSpec`` with an explicit account list (``issue_command.env`` and
        ``token_table`` included); used by discovery campaigns so they mint exactly like runs."""
        return cls._from_auth_spec(auth, accounts=accounts)

    @classmethod
    def from_app_spec(cls, app: Any) -> AuthDeclaration:
        """From the domain ``AppSpec.auth`` (0.9/0.11): ``auth.accounts``, or every synthetic account."""
        auth = getattr(app, "auth", None)
        if auth is None:
            return cls()
        accounts = list(getattr(auth, "accounts", None) or []) or [
            str(a) for a in getattr(app, "synthetic_accounts", None) or []
        ]
        return cls._from_auth_spec(auth, accounts=accounts)

    @classmethod
    def from_launch_manifest(cls, manifest: Any) -> AuthDeclaration:
        """From ``LaunchManifest.auth`` (copied from ``AppSpec.auth`` by ``compile_launch_manifest``).

        The manifest does not carry ``synthetic_accounts``, so only ``auth.accounts`` are required in
        the command's output; with an empty list every valid account the command prints is kept."""
        auth = getattr(manifest, "auth", None)
        if auth is None:
            return cls()
        return cls._from_auth_spec(auth, accounts=list(getattr(auth, "accounts", None) or []))

    @classmethod
    def from_manifest(cls, manifest: Any) -> AuthDeclaration:
        """From ``bugclone_adapter_sdk.app_manifest.AppManifest`` (duck-typed: no import needed)."""
        accounts = [
            str(a.id)
            for a in getattr(manifest, "synthetic_accounts", []) or []
            if getattr(a, "credential", "bearer_token") == "bearer_token"
        ]
        return cls._from_auth_spec(manifest.auth, accounts=accounts)

    @classmethod
    def from_manifest_file(cls, path: Path) -> AuthDeclaration:
        """Load ``bugclone.app.yaml`` with the adapter SDK and return its auth declaration."""
        try:
            from bugclone_adapter_sdk.app_manifest import load_app_manifest
        except ImportError as exc:  # pragma: no cover - the workspace always installs it
            raise ValidationFailedError(
                "reading bugclone.app.yaml needs bugclone-adapter-sdk on the launcher host",
                details={"remediation": "install bugclone-runner[host]"},
            ) from exc
        return cls.from_manifest(load_app_manifest(Path(path)))

    @classmethod
    def from_snapshot(cls, snapshot_dir: Path) -> AuthDeclaration | None:
        """The auth declaration of the snapshot's ``bugclone.app.yaml`` (``None`` without a manifest)."""
        from bugclone_adapter_sdk.app_manifest import find_app_manifest

        found = find_app_manifest(Path(snapshot_dir))
        return None if found is None else cls.from_manifest_file(found)


def parse_token_map(stdout: bytes, *, expected: Iterable[str] = ()) -> dict[str, str]:
    """Validate the issue command's ``{"account": "token"}`` output. Errors never quote tokens."""
    if len(stdout) > MAX_TOKEN_OUTPUT:
        raise ValidationFailedError("token issue output is too large")
    text = stdout.decode("utf-8", errors="replace").strip()
    doc: Any = None
    for line in reversed(text.splitlines()):
        candidate = line.strip()
        if candidate.startswith("{"):
            try:
                doc = json.loads(candidate)
            except ValueError:
                continue
            break
    if doc is None:
        try:
            doc = json.loads(text)
        except ValueError as exc:
            raise ValidationFailedError("token issue output is not a JSON object") from exc
    if not isinstance(doc, dict):
        raise ValidationFailedError("token issue output is not a JSON object")
    tokens: dict[str, str] = {}
    for account, token in doc.items():
        if not isinstance(account, str) or not ACCOUNT_PATTERN.fullmatch(account):
            raise ValidationFailedError("token issue output names an invalid account id")
        if not isinstance(token, str) or not _TOKEN_PATTERN.fullmatch(token):
            raise ValidationFailedError("token issue output has an invalid token", details={"account": account})
        tokens[account] = token
    wanted = list(expected)
    missing = sorted(set(wanted) - set(tokens))
    if missing:
        raise ValidationFailedError("token issue output misses declared accounts", details={"accounts": missing})
    if wanted:
        tokens = {k: v for k, v in tokens.items() if k in set(wanted)}
    return tokens


class TokenVault:
    """Per-sandbox actor credentials minted at seed time; memory only, dropped on cleanup."""

    def __init__(self) -> None:
        self._headers: dict[str, dict[str, dict[str, str]]] = {}

    def store(self, runtime_id: str, declaration: AuthDeclaration, tokens: Mapping[str, str]) -> list[str]:
        prefix = "Bearer " if declaration.scheme == "bearer" else ""
        self._headers[runtime_id] = {
            account: {declaration.header: f"{prefix}{token}"} for account, token in sorted(tokens.items())
        }
        return sorted(tokens)

    def resolve(self, runtime_id: str, actor: str) -> ActorCredential | None:
        headers = self._headers.get(runtime_id, {}).get(actor)
        return None if headers is None else ActorCredential(headers=dict(headers))

    def accounts(self, runtime_id: str) -> list[str]:
        return sorted(self._headers.get(runtime_id, {}))

    def secret_values(self, runtime_id: str) -> list[str]:
        """Every token (with and without its scheme prefix) for log redaction."""
        values: list[str] = []
        for headers in self._headers.get(runtime_id, {}).values():
            for value in headers.values():
                values.append(value)
                values.append(value.split(" ", 1)[-1])
        return sorted(set(values), key=len, reverse=True)

    def forget(self, runtime_id: str) -> None:
        self._headers.pop(runtime_id, None)
