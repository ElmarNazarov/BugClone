# SPDX-License-Identifier: Apache-2.0
"""API settings (implementation guide §4). Every value comes from ``BUGCLONE_*`` environment variables."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_API_PORT = 7460
DEFAULT_WEB_ORIGINS = ["http://127.0.0.1:7461", "http://localhost:7461"]
# JWKS keys are public keys: only asymmetric JWS algorithms are meaningful (never "none" or HMAC).
ASYMMETRIC_JWS_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BUGCLONE_", extra="ignore", validate_default=True)

    # --- shared settings (guide §4) ---------------------------------------------------------------
    home: Path = Field(default_factory=lambda: Path.home() / ".bugclone")
    database_url: str | None = None
    api_url: str = f"http://127.0.0.1:{DEFAULT_API_PORT}"
    web_url: str = "http://127.0.0.1:7461"
    artifact_backend: Literal["fs", "s3"] = "fs"
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_prefix: str = ""
    s3_access_key_id: str | None = None
    s3_secret_access_key: SecretStr | None = None
    engine_bin: str | None = None
    workflow_backend: Literal["local", "temporal"] = "local"
    temporal_address: str = "temporal:7233"
    llm_provider: Literal["mock", "ollama", "openai_compatible", "openai", "anthropic"] = "mock"
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key_ref: str | None = None
    runner_image: str = "bugclone/runner:dev"
    browser_image: str = "bugclone/browser-runner:dev"
    signing_key_file: Path | None = None
    capsule_signing_key_file: Path | None = Field(
        default=None,
        description="Capsule Ed25519 private key the orchestrator keeps (same variable as the worker); the API only "
        "reads the public half next to it (<stem>.pub.pem). Default <home>/keys/capsule-ed25519.pem",
    )
    capsule_signing_public_key_file: Path | None = Field(
        default=None,
        description="Explicit path of the capsule public key PEM (deployments that mount only the public half)",
    )
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_algorithms: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["RS256", "ES256"])
    oidc_operator_subjects: Annotated[list[str], NoDecode] = Field(default_factory=list)
    oidc_jwks_cache_seconds: int = Field(default=300, ge=10)
    telemetry: Literal["off", "local"] = "off"

    # --- API process ------------------------------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = DEFAULT_API_PORT
    auto_migrate: bool = True
    docs_enabled: bool = True
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: list(DEFAULT_WEB_ORIGINS))
    api_workers: int = Field(
        default=1,
        ge=1,
        le=64,
        description="API worker processes (uvicorn --workers); more than one needs rate_limit_backend=database",
    )
    rate_limit_backend: Literal["memory", "database"] = Field(
        default="memory",
        description="memory: per-process token buckets; database: buckets shared by every process and replica "
        "(PostgreSQL only)",
    )
    rate_limit_per_second: float = Field(default=20.0, gt=0)
    rate_limit_burst: int = Field(default=120, ge=1)
    auth_failure_burst: int = Field(default=30, ge=1)
    max_json_body_bytes: int = Field(default=1024 * 1024, ge=1024)
    max_upload_mib: int = Field(default=100, ge=1, description="Hard cap; project policy may only lower it")
    max_snapshot_mib: int = Field(default=512, ge=1)
    upload_validation_isolated: bool = Field(
        default=True, description="Validate uploads in a separate Python process (bugclone_media isolated mode)"
    )
    upload_validation_timeout_seconds: float = Field(default=120.0, ge=5, le=900)
    upload_scan_max_mib: int = Field(
        default=32, ge=1, le=512, description="Uploads above this size are not privacy-scanned (blocked externally)"
    )
    upload_sanitize_max_mib: int = Field(
        default=16, ge=1, le=256, description="Largest text/JSON/HAR upload for which a sanitized copy is produced"
    )
    adapter_trust_policy: Path | None = Field(
        default=None,
        description="Plugin trust policy (YAML/JSON); default <home>/adapters/trust-policy.yaml when present",
    )
    allow_local_repo_paths: bool = Field(
        default=True, description="Allow POST /sources with repo_path (loopback clients only; disable in team mode)"
    )
    download_link_ttl_seconds: int = Field(default=300, ge=10, le=300)
    bootstrap_token_ttl_days: int = Field(default=365, ge=1, le=3650)
    bootstrap_loopback_only: bool = True
    sse_poll_interval_seconds: float = Field(default=0.5, gt=0)
    sse_ping_seconds: int = Field(default=15, ge=1)
    sse_max_seconds: int = Field(default=3600, ge=1)
    sse_authz_recheck_seconds: float = Field(default=10.0, gt=0)
    idempotency_ttl_hours: int = Field(default=24, ge=1)
    approval_ttl_seconds: int = Field(default=3600, ge=60, le=7 * 86_400)
    metrics_require_auth: bool = True
    metrics_token: SecretStr | None = Field(
        default=None,
        description="Bearer token accepted on /metrics only (Prometheus scrape without the admin token); "
        "at least 32 characters",
    )
    metrics_token_file: Path | None = Field(
        default=None, description="File holding the /metrics scrape token (re-read on each scrape)"
    )
    worker_unhealthy_after_seconds: int = Field(default=60, ge=5)

    @field_validator("cors_origins", "oidc_operator_subjects", "oidc_algorithms", mode="before")
    @classmethod
    def _csv(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("oidc_algorithms", mode="after")
    @classmethod
    def _asymmetric_only(cls, value: list[str]) -> list[str]:
        rejected = sorted(set(value) - ASYMMETRIC_JWS_ALGORITHMS)
        if rejected:
            raise ValueError(f"unsupported OIDC algorithms {rejected}; use asymmetric JWS algorithms only")
        if not value:
            raise ValueError("at least one OIDC algorithm is required")
        return value

    @field_validator("metrics_token", mode="after")
    @classmethod
    def _strong_metrics_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().strip()) < 32:
            raise ValueError("metrics_token must have at least 32 characters")
        return value

    @field_validator("home", mode="after")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        return value.expanduser()

    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = (self.home / "bugclone.db").resolve()
        return f"sqlite+aiosqlite:///{db_path.as_posix()}"

    def resolved_signing_key_file(self) -> Path:
        return self.signing_key_file or self.home / "signing.key"

    def resolved_capsule_public_key_file(self) -> Path:
        """Public half of the capsule signing key (``bugclone_orchestrator.signing.public_key_path``)."""
        if self.capsule_signing_public_key_file is not None:
            return self.capsule_signing_public_key_file
        private = self.capsule_signing_key_file or self.home / "keys" / "capsule-ed25519.pem"
        return private.with_name(private.stem + ".pub.pem")

    @property
    def token_file(self) -> Path:
        return self.home / "token"

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_audience and self.oidc_jwks_url)

    @property
    def tmp_dir(self) -> Path:
        return self.home / "tmp"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
