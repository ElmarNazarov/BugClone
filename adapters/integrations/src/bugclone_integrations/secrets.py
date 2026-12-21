# SPDX-License-Identifier: Apache-2.0
"""Secret references.

Integration credentials are never stored in configuration. ``IntegrationConfig.secret_ref`` and
``webhook_secret_ref`` hold a *reference*:

* ``env:NAME`` or a bare ``NAME`` (upper-case env var name) - read from the process environment;
* ``file:/path/to/secret`` - first line of a small file (Docker/Kubernetes secrets);
* ``keyring:name`` - the OS keyring (service ``bugclone``), only when the optional ``keyring``
  package is installed.

Resolved values are wrapped in :class:`Secret`, whose ``repr``/``str`` never reveal the value.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from bugclone_domain.errors import ValidationFailedError
from bugclone_integrations.errors import SecretResolutionError

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_BARE_ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
_KEYRING_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-/]{1,128}$")
KEYRING_SERVICE = "bugclone"

SecretScheme = Literal["env", "file", "keyring"]


@dataclass(frozen=True, slots=True)
class Secret:
    """A resolved secret value. ``repr`` and ``str`` are masked; call :meth:`reveal` explicitly."""

    _value: str = field(repr=False)

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"

    def __bool__(self) -> bool:
        return bool(self._value)


@dataclass(frozen=True, slots=True)
class SecretRef:
    scheme: SecretScheme
    name: str

    @classmethod
    def parse(cls, ref: str) -> SecretRef:
        """Parse a reference string. Raises ``ValidationFailedError`` for anything that is not a ref.

        The error message never echoes the input, because a misconfigured value may be a literal
        token pasted where a reference was expected.
        """
        if not isinstance(ref, str) or not ref.strip():
            raise ValidationFailedError("secret reference is empty")
        ref = ref.strip()
        scheme, sep, rest = ref.partition(":")
        if sep and scheme == "env":
            if _ENV_NAME_RE.match(rest):
                return cls("env", rest)
            raise ValidationFailedError("invalid env secret reference: expected env:NAME")
        if sep and scheme == "file":
            if rest and "\x00" not in rest:
                return cls("file", rest)
            raise ValidationFailedError("invalid file secret reference: expected file:/path")
        if sep and scheme == "keyring":
            if _KEYRING_NAME_RE.match(rest):
                return cls("keyring", rest)
            raise ValidationFailedError("invalid keyring secret reference: expected keyring:name")
        if not sep and _BARE_ENV_RE.match(ref):
            return cls("env", ref)
        raise ValidationFailedError(
            "value is not a secret reference; use env:NAME, file:/path or keyring:name and never a literal secret"
        )

    def __str__(self) -> str:
        return f"{self.scheme}:{self.name}"


def is_secret_ref(value: str) -> bool:
    try:
        SecretRef.parse(value)
    except ValidationFailedError:
        return False
    return True


@runtime_checkable
class SecretResolver(Protocol):
    def resolve(self, ref: SecretRef | str, *, provider: str = "integration") -> Secret: ...


class DefaultSecretResolver:
    """Resolve references from the environment, small files or the OS keyring.

    ``allowed_file_roots`` (optional) restricts ``file:`` references to the given directories.
    """

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        allowed_file_roots: Sequence[Path] | None = None,
        max_file_bytes: int = 65_536,
    ) -> None:
        self._env = env
        self._roots = [p.resolve() for p in allowed_file_roots] if allowed_file_roots is not None else None
        self._max_file_bytes = max_file_bytes

    def resolve(self, ref: SecretRef | str, *, provider: str = "integration") -> Secret:
        parsed = ref if isinstance(ref, SecretRef) else SecretRef.parse(ref)
        if parsed.scheme == "env":
            return self._from_env(parsed, provider)
        if parsed.scheme == "file":
            return self._from_file(parsed, provider)
        return self._from_keyring(parsed, provider)

    def _from_env(self, ref: SecretRef, provider: str) -> Secret:
        env = self._env if self._env is not None else os.environ
        value = env.get(ref.name)
        if not value:
            raise SecretResolutionError(
                f"secret reference {ref} is not set",
                provider=provider,
                operation="resolve_secret",
                remediation=f"export the environment variable {ref.name} for the API/worker process",
            )
        return Secret(value.strip())

    def _from_file(self, ref: SecretRef, provider: str) -> Secret:
        path = Path(ref.name).expanduser()
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            raise SecretResolutionError(
                "secret file reference cannot be read",
                provider=provider,
                operation="resolve_secret",
                remediation="check that the referenced secret file exists and is readable by the service",
            ) from None
        if self._roots is not None and not any(resolved.is_relative_to(root) for root in self._roots):
            raise SecretResolutionError(
                "secret file reference is outside the allowed secret directories",
                provider=provider,
                operation="resolve_secret",
                remediation="move the secret file into an allowed secrets directory",
            )
        try:
            if not resolved.is_file() or resolved.stat().st_size > self._max_file_bytes:
                raise SecretResolutionError(
                    "secret file reference is not a small regular file",
                    provider=provider,
                    operation="resolve_secret",
                    remediation=f"store only the secret value (at most {self._max_file_bytes} bytes) in the file",
                )
            raw = resolved.read_text(encoding="utf-8")
        except OSError:
            raise SecretResolutionError(
                "secret file reference cannot be read",
                provider=provider,
                operation="resolve_secret",
                remediation="check the file permissions of the referenced secret file",
            ) from None
        value = raw.strip().splitlines()[0].strip() if raw.strip() else ""
        if not value:
            raise SecretResolutionError(
                "secret file reference is empty",
                provider=provider,
                operation="resolve_secret",
                remediation="write the secret value into the referenced file",
            )
        return Secret(value)

    def _from_keyring(self, ref: SecretRef, provider: str) -> Secret:
        try:
            import keyring  # type: ignore[import-not-found,import-untyped,unused-ignore]
        except ImportError:
            raise SecretResolutionError(
                "keyring secret references need the optional 'keyring' package",
                provider=provider,
                operation="resolve_secret",
                remediation="install bugclone-integrations[keyring] or use an env:/file: reference",
            ) from None
        try:
            value = keyring.get_password(KEYRING_SERVICE, ref.name)
        except Exception:  # keyring backends raise backend-specific errors
            raise SecretResolutionError(
                "the OS keyring backend is not available",
                provider=provider,
                operation="resolve_secret",
                remediation="configure a keyring backend or use an env:/file: reference",
            ) from None
        if not value:
            raise SecretResolutionError(
                f"keyring entry {ref} is not set",
                provider=provider,
                operation="resolve_secret",
                remediation=f"store the secret with: keyring set {KEYRING_SERVICE} {ref.name}",
            )
        return Secret(value)


__all__ = ["DefaultSecretResolver", "Secret", "SecretRef", "SecretResolver", "is_secret_ref"]
