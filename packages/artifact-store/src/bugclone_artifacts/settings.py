# SPDX-License-Identifier: Apache-2.0
"""Store configuration from environment / application settings (guide §4) and ``make_store``."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, SecretStr

from bugclone_artifacts.filesystem import FilesystemCAS
from bugclone_artifacts.s3 import S3CAS
from bugclone_artifacts.tokens import load_or_create_signing_key
from bugclone_domain.errors import ValidationFailedError

_TRUE = frozenset({"1", "true", "yes", "on"})


class ArtifactStoreSettings(BaseModel):
    """Resolved store settings. ``fs_root`` defaults to ``{home}/cas``."""

    backend: Literal["fs", "s3"] = "fs"
    home: Path = Path("~/.bugclone")
    fs_root: Path | None = None
    s3_bucket: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_prefix: str = ""
    s3_addressing_style: Literal["path", "virtual", "auto"] = "path"
    s3_create_bucket: bool = False
    signing_key_file: Path | None = None

    @property
    def resolved_home(self) -> Path:
        return self.home.expanduser()

    @property
    def resolved_fs_root(self) -> Path:
        return (self.fs_root or self.resolved_home / "cas").expanduser()

    @property
    def resolved_signing_key_file(self) -> Path:
        return (self.signing_key_file or self.resolved_home / "signing.key").expanduser()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> ArtifactStoreSettings:
        """Read ``BUGCLONE_HOME``, ``BUGCLONE_ARTIFACT_BACKEND``, ``BUGCLONE_CAS_ROOT``,
        ``BUGCLONE_S3_*`` and ``BUGCLONE_SIGNING_KEY_FILE``."""
        env = os.environ if environ is None else environ
        secret = env.get("BUGCLONE_S3_SECRET_ACCESS_KEY")
        secret_file = env.get("BUGCLONE_S3_SECRET_ACCESS_KEY_FILE")
        if not secret and secret_file:
            secret = Path(secret_file).expanduser().read_text(encoding="utf-8").strip()
        backend = (env.get("BUGCLONE_ARTIFACT_BACKEND") or "fs").strip().lower()
        if backend not in ("fs", "s3"):
            raise ValidationFailedError("BUGCLONE_ARTIFACT_BACKEND must be 'fs' or 's3'")
        style = (env.get("BUGCLONE_S3_ADDRESSING_STYLE") or "path").strip().lower()
        if style not in ("path", "virtual", "auto"):
            raise ValidationFailedError("BUGCLONE_S3_ADDRESSING_STYLE must be 'path', 'virtual' or 'auto'")
        return cls(
            backend=backend,  # type: ignore[arg-type]
            home=Path(env.get("BUGCLONE_HOME") or "~/.bugclone"),
            fs_root=Path(env["BUGCLONE_CAS_ROOT"]) if env.get("BUGCLONE_CAS_ROOT") else None,
            s3_bucket=env.get("BUGCLONE_S3_BUCKET") or None,
            s3_endpoint_url=env.get("BUGCLONE_S3_ENDPOINT_URL") or None,
            s3_region=env.get("BUGCLONE_S3_REGION") or None,
            s3_access_key_id=env.get("BUGCLONE_S3_ACCESS_KEY_ID") or None,
            s3_secret_access_key=SecretStr(secret) if secret else None,
            s3_prefix=env.get("BUGCLONE_S3_PREFIX") or "",
            s3_addressing_style=style,  # type: ignore[arg-type]
            s3_create_bucket=(env.get("BUGCLONE_S3_CREATE_BUCKET") or "").strip().lower() in _TRUE,
            signing_key_file=Path(env["BUGCLONE_SIGNING_KEY_FILE"]) if env.get("BUGCLONE_SIGNING_KEY_FILE") else None,
        )


_ATTRIBUTE_ALIASES: dict[str, tuple[str, ...]] = {
    "backend": ("artifact_backend", "backend"),
    "home": ("home", "bugclone_home"),
    "fs_root": ("cas_root", "fs_root", "artifact_root"),
    "s3_bucket": ("s3_bucket",),
    "s3_endpoint_url": ("s3_endpoint_url",),
    "s3_region": ("s3_region",),
    "s3_access_key_id": ("s3_access_key_id",),
    "s3_secret_access_key": ("s3_secret_access_key",),
    "s3_prefix": ("s3_prefix",),
    "s3_addressing_style": ("s3_addressing_style",),
    "s3_create_bucket": ("s3_create_bucket",),
    "signing_key_file": ("signing_key_file",),
}


def coerce_settings(settings: Any = None) -> ArtifactStoreSettings:
    """Accept ``None`` (environment), an ``ArtifactStoreSettings``, an env-style mapping, or any
    application settings object exposing ``artifact_backend``/``home``/``s3_*`` attributes."""
    if settings is None:
        return ArtifactStoreSettings.from_env()
    if isinstance(settings, ArtifactStoreSettings):
        return settings
    if isinstance(settings, Mapping):
        return ArtifactStoreSettings.from_env(settings)
    values: dict[str, Any] = {}
    for field, aliases in _ATTRIBUTE_ALIASES.items():
        for alias in aliases:
            value = getattr(settings, alias, None)
            if value is not None:
                if hasattr(value, "value") and field in ("backend", "s3_addressing_style"):
                    value = value.value
                values[field] = value
                break
    return ArtifactStoreSettings.model_validate(values)


def make_store(settings: Any = None) -> FilesystemCAS | S3CAS:
    """Build the configured store: ``fs`` -> ``FilesystemCAS({home}/cas)``, ``s3`` -> ``S3CAS``."""
    cfg = coerce_settings(settings)
    if cfg.backend == "fs":
        return FilesystemCAS(cfg.resolved_fs_root)
    if not cfg.s3_bucket:
        raise ValidationFailedError("BUGCLONE_S3_BUCKET is required when BUGCLONE_ARTIFACT_BACKEND=s3")
    return S3CAS(
        cfg.s3_bucket,
        prefix=cfg.s3_prefix,
        endpoint_url=cfg.s3_endpoint_url,
        region_name=cfg.s3_region,
        access_key_id=cfg.s3_access_key_id,
        secret_access_key=cfg.s3_secret_access_key.get_secret_value() if cfg.s3_secret_access_key else None,
        addressing_style=cfg.s3_addressing_style,
        create_bucket=cfg.s3_create_bucket,
    )


def signing_key(settings: Any = None) -> bytes:
    """Download-signing key from ``BUGCLONE_SIGNING_KEY_FILE`` / ``{home}/signing.key`` (generated)."""
    return load_or_create_signing_key(coerce_settings(settings).resolved_signing_key_file)
