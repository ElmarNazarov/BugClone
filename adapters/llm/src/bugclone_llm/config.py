# SPDX-License-Identifier: Apache-2.0
"""Provider configuration (guide §4, §6) and destination locality.

API keys are never part of the configuration: ``api_key_ref`` names where the key lives
(``env:NAME``, a bare environment variable name, or ``file:PATH``) and is resolved only at request
time by :mod:`bugclone_llm.secrets`.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from bugclone_domain.enums import ProviderLocality
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.common import StrictModel

ProviderKind = Literal["mock", "ollama", "openai_compatible", "openai", "anthropic"]
PROVIDER_KINDS: tuple[str, ...] = ("mock", "ollama", "openai_compatible", "openai", "anthropic")

DEFAULT_MOCK_MODEL = "mock-deterministic-v1"
DEFAULT_BASE_URLS: dict[str, str] = {
    "ollama": "http://127.0.0.1:11434",
    "openai": "https://api.openai.com",
    "anthropic": "https://api.anthropic.com",
}
# Kinds whose destination is always a third-party cloud regardless of base_url (a local proxy in
# front of a cloud API must not be treated as local).
ALWAYS_REMOTE: frozenset[str] = frozenset({"openai", "anthropic"})

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
# Literal secrets that must never be placed in a *reference* field.
_LITERAL_SECRET_RE = re.compile(r"^(sk-|sk_|xox[abprs]-|ghp_|gho_|github_pat_|AKIA|AIza|eyJ)", re.IGNORECASE)


def _validate_key_ref(ref: str) -> str:
    ref = ref.strip()
    if not ref:
        raise ValueError("api_key_ref must not be empty")
    if _LITERAL_SECRET_RE.match(ref) or ref.lower().startswith("env:sk-"):
        raise ValueError("api_key_ref must reference a secret (env:NAME or file:PATH), never contain it")
    if ref.startswith("env:"):
        name = ref[4:]
        if not _ENV_NAME_RE.match(name):
            raise ValueError("api_key_ref env: name must be an environment variable name")
        return ref
    if ref.startswith("file:"):
        if len(ref) <= 5:
            raise ValueError("api_key_ref file: needs a path")
        return ref
    if _ENV_NAME_RE.match(ref):
        return ref
    raise ValueError("api_key_ref must be env:NAME, file:PATH or a bare environment variable name")


class ProviderConfig(StrictModel):
    """Model provider selection. Guide §6: ``kind``, ``base_url``, ``model``, ``api_key_ref``, ``timeout_s``."""

    # A mistakenly pasted literal key must not be echoed back in validation errors.
    model_config = ConfigDict(hide_input_in_errors=True)

    kind: ProviderKind = "mock"
    base_url: str | None = None
    model: str = Field(min_length=1, max_length=200)
    api_key_ref: str | None = None
    timeout_s: float = Field(default=60, gt=0, le=900)
    max_retries: int = Field(default=2, ge=0, le=5, description="Transport retries for transient errors")
    backoff_base_s: float = Field(default=0.5, ge=0, le=30)
    max_response_bytes: int = Field(default=4 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024)
    context_limit: int | None = Field(default=None, ge=256)
    supports_vision: bool | None = Field(default=None, description="Override detected vision support")
    input_cost_per_mtok: float | None = Field(default=None, ge=0, description="USD per 1M input tokens, if known")
    output_cost_per_mtok: float | None = Field(default=None, ge=0, description="USD per 1M output tokens, if known")
    fixtures_dir: str | None = Field(default=None, description="Mock provider: recorded replay fixtures directory")
    replay_only: bool = Field(default=False, description="Mock provider: fail on fixture miss instead of rules")

    @field_validator("api_key_ref")
    @classmethod
    def _key_ref(cls, v: str | None) -> str | None:
        return None if v is None else _validate_key_ref(v)

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().rstrip("/")
        parts = urlsplit(v)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("base_url must be an absolute http(s) URL")
        if parts.username or parts.password:
            raise ValueError("base_url must not embed credentials; use api_key_ref")
        if parts.query or parts.fragment:
            raise ValueError("base_url must not contain a query or fragment")
        return v

    @model_validator(mode="after")
    def _kind_requirements(self) -> ProviderConfig:
        if self.kind == "openai_compatible" and not self.base_url:
            raise ValueError("openai_compatible requires base_url")
        if self.kind in ("openai", "anthropic") and not self.api_key_ref:
            raise ValueError(f"{self.kind} requires api_key_ref (env:NAME or file:PATH)")
        return self

    def effective_base_url(self) -> str | None:
        if self.base_url:
            return self.base_url
        return DEFAULT_BASE_URLS.get(self.kind)

    def locality(self) -> ProviderLocality:
        return provider_locality(self.kind, self.effective_base_url())

    def destination(self) -> str:
        """Human-readable destination shown in previews (never contains credentials)."""
        if self.kind == "mock":
            return "in-process mock provider (no network egress)"
        url = self.effective_base_url() or ""
        host = urlsplit(url).hostname or "unknown"
        return f"{self.locality().value}:{host}"


def _is_local_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    # Single-label names (e.g. a compose service called ``ollama``) cannot be public internet hosts.
    return "." not in host and bool(host)


def locality_for_url(url: str | None) -> ProviderLocality:
    """Loopback, ``*.localhost`` and single-label service names are LOCAL; everything else REMOTE."""
    if not url:
        return ProviderLocality.REMOTE
    host = urlsplit(url).hostname
    if host and _is_local_host(host):
        return ProviderLocality.LOCAL
    return ProviderLocality.REMOTE


def provider_locality(kind: str, base_url: str | None) -> ProviderLocality:
    if kind == "mock":
        return ProviderLocality.MOCK
    if kind in ALWAYS_REMOTE:
        return ProviderLocality.REMOTE
    return locality_for_url(base_url)


def config_from_env(environ: Mapping[str, str] | None = None) -> ProviderConfig:
    """Build a :class:`ProviderConfig` from ``BUGCLONE_LLM_*`` variables (default: mock, no egress)."""
    env = os.environ if environ is None else environ
    kind = (env.get("BUGCLONE_LLM_PROVIDER") or "mock").strip().lower()
    if kind not in PROVIDER_KINDS:
        raise ValidationFailedError(
            f"unknown BUGCLONE_LLM_PROVIDER {kind!r}",
            details={"allowed": list(PROVIDER_KINDS)},
        )
    model = (env.get("BUGCLONE_LLM_MODEL") or "").strip()
    if not model:
        if kind != "mock":
            raise ValidationFailedError(
                f"BUGCLONE_LLM_MODEL is required for provider {kind!r}",
                details={"remediation": "set BUGCLONE_LLM_MODEL to the model id configured for this provider"},
            )
        model = DEFAULT_MOCK_MODEL
    data: dict[str, object] = {"kind": kind, "model": model}
    if env.get("BUGCLONE_LLM_BASE_URL"):
        data["base_url"] = env["BUGCLONE_LLM_BASE_URL"]
    if env.get("BUGCLONE_LLM_API_KEY_REF"):
        data["api_key_ref"] = env["BUGCLONE_LLM_API_KEY_REF"]
    if env.get("BUGCLONE_LLM_TIMEOUT_S"):
        data["timeout_s"] = env["BUGCLONE_LLM_TIMEOUT_S"]
    if env.get("BUGCLONE_LLM_FIXTURES_DIR"):
        data["fixtures_dir"] = env["BUGCLONE_LLM_FIXTURES_DIR"]
    if (env.get("BUGCLONE_LLM_REPLAY_ONLY") or "").strip().lower() in ("1", "true", "yes"):
        data["replay_only"] = True
    try:
        return ProviderConfig.model_validate(data)
    except ValidationError as exc:
        problems = [f"{'.'.join(str(p) for p in e['loc']) or 'config'}: {e['msg']}" for e in exc.errors()]
        raise ValidationFailedError("invalid model provider configuration", details={"problems": problems}) from None
