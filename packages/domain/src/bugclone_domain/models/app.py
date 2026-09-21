"""AppSpec v1 and LaunchManifest (§6.3, §5.4).

AppSpec is built by an app adapter from a user source + template. Only a *compiled and approved*
LaunchManifest is ever executed by the Runner Launcher. Secrets never appear in these schemas:
``env_keys`` lists names that the trusted launcher injects at runtime from a synthetic provider.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator

from bugclone_domain.enums import RunProfile, SandboxState
from bugclone_domain.models.common import StrictModel
from bugclone_domain.version import APP_SCHEMA, LAUNCH_SCHEMA

SERVICE_NAME_PATTERN = r"^[a-z][a-z0-9-]{0,30}$"
ENV_KEY_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}$"


class ServiceRole(StrEnum):
    TARGET_DATABASE = "target_database"
    BACKEND = "backend"
    FRONTEND = "frontend"
    WORKER = "worker"
    DEPENDENCY = "dependency"
    MOCK = "mock"
    BROKER = "broker"
    CACHE = "cache"


class HealthcheckKind(StrEnum):
    PG_READY = "pg_ready"
    MYSQL_READY = "mysql_ready"
    MONGO_READY = "mongo_ready"
    REDIS_READY = "redis_ready"
    HTTP_READY = "http_ready"
    TCP_READY = "tcp_ready"
    COMMAND = "command"
    NONE = "none"


class HealthSpec(StrictModel):
    kind: HealthcheckKind = HealthcheckKind.HTTP_READY
    path: str = "/healthz"
    port: int | None = Field(default=None, ge=1, le=65535)
    argv: list[str] | None = None
    interval_s: float = Field(default=2.0, gt=0, le=60)
    timeout_s: float = Field(default=120.0, gt=0, le=1800)
    retries: int = Field(default=60, ge=1, le=1000)


class VolumeSpec(StrictModel):
    name: str = Field(pattern=SERVICE_NAME_PATTERN)
    mount_path: str
    kind: Literal["ephemeral", "tmpfs"] = "ephemeral"

    @field_validator("mount_path")
    @classmethod
    def _absolute_container_path(cls, v: str) -> str:
        if not v.startswith("/") or ".." in v.split("/"):
            raise ValueError("mount_path must be an absolute container path without '..'")
        return v


class ServiceSpec(StrictModel):
    name: str = Field(pattern=SERVICE_NAME_PATTERN)
    role: ServiceRole
    image: str | None = Field(default=None, description="Digest-pinned image (name@sha256:...) or approved local tag")
    build_context_ref: str | None = Field(default=None, description="Relative directory inside the source snapshot")
    dockerfile: str | None = None
    internal_port: int | None = Field(default=None, ge=1, le=65535)
    healthcheck: HealthSpec = Field(default_factory=HealthSpec)
    env: dict[str, str] = Field(default_factory=dict, description="Non-secret literal values only")
    env_keys: list[str] = Field(default_factory=list, description="Names injected at runtime (values never stored)")
    command: list[str] | None = None
    depends_on: list[str] = Field(default_factory=list)
    volumes: list[VolumeSpec] = Field(default_factory=list)

    @field_validator("env_keys")
    @classmethod
    def _env_key_names(cls, v: list[str]) -> list[str]:
        import re

        for key in v:
            if not re.match(ENV_KEY_PATTERN, key):
                raise ValueError(f"invalid env key name: {key!r}")
        return v


class RuntimeSpec(StrictModel):
    profile: RunProfile = RunProfile.LOCAL_TRUSTED
    network: Literal["isolated"] = "isolated"
    allow_egress: list[str] = Field(default_factory=list)
    cpu_cores: float = Field(default=4.0, gt=0, le=64)
    memory_mib: int = Field(default=8192, ge=128)
    disk_mib: int = Field(default=20_480, ge=256)
    pids: int = Field(default=512, ge=16)
    ttl_seconds: int = Field(default=3600, ge=30)


class AppSourceLock(StrictModel):
    commit: str | None = None
    snapshot_sha256: str | None = None


class AppSpec(StrictModel):
    schema_version: Literal["bugclone.app.v1"] = APP_SCHEMA
    source: AppSourceLock
    adapter: str
    adapter_version: str = "1"
    services: list[ServiceSpec] = Field(min_length=1)
    runtime: RuntimeSpec = Field(default_factory=RuntimeSpec)
    env_keys: list[str] = Field(default_factory=list)
    fixture_hook: str | None = "approved_adapter_seed"
    database_service: str | None = None
    api_service: str | None = None
    ui_service: str | None = None
    openapi_path: str | None = None
    schema_sql_path: str | None = Field(default=None, description="Relative path of schema DDL inside the snapshot")
    synthetic_accounts: list[str] = Field(default_factory=list, description="Synthetic actor ids the app supports")
    notes: list[str] = Field(default_factory=list)


class PolicyViolation(StrictModel):
    rule: str
    field: str
    message: str


class PolicyDecision(StrictModel):
    allowed: bool
    violations: list[PolicyViolation] = Field(default_factory=list)


class LaunchManifest(StrictModel):
    """Safe, compiled launch plan. The only thing the Runner Launcher accepts (besides a lease)."""

    schema_version: Literal["bugclone.launch.v1"] = LAUNCH_SCHEMA
    manifest_id: str
    project_id: str
    run_id: str
    app_spec_hash: str
    snapshot_sha256: str | None = None
    services: list[ServiceSpec]
    runtime: RuntimeSpec
    build_egress_allowed: bool = False
    labels: dict[str, str] = Field(default_factory=dict)
    policy_version: str = "1"


class ApprovedLaunchManifest(StrictModel):
    manifest: LaunchManifest
    approval_id: str | None = None
    scope_hash: str


class LeaseToken(StrictModel):
    lease_id: str
    holder: str
    expires_at: datetime


class RuntimeRef(StrictModel):
    runtime_id: str
    run_id: str
    status: SandboxState
    network_name: str
    endpoints: dict[str, str] = Field(default_factory=dict, description="service -> sandbox-local URL")
    expires_at: datetime
    resource_usage: dict[str, Any] = Field(default_factory=dict)
    executor_id: str = "local-docker"


class CleanupReceipt(StrictModel):
    runtime_id: str
    cleaned: bool
    removed: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    reason: str = ""
