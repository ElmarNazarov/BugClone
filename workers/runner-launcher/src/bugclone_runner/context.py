# SPDX-License-Identifier: Apache-2.0
"""Execution context handed to the in-sandbox executor (``/in/context.json``).

The context carries sandbox-local endpoints and synthetic test credentials only. It is delivered with
``docker cp`` into a created executor container and is never persisted by the launcher.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bugclone_domain.models.platform import EventPlan


class _ContextModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatabaseEndpoint(_ContextModel):
    engine: Literal["postgresql"] = "postgresql"
    host: str
    port: int = Field(default=5432, ge=1, le=65535)
    user: str = "postgres"
    password: str | None = None
    dbname: str = "postgres"


class ActorCredential(_ContextModel):
    """Synthetic credential material for one actor, injected as request headers."""

    headers: dict[str, str] = Field(default_factory=dict)


class HttpEventTransport(_ContextModel):
    """Event steps delivered over HTTP to a sandbox service (webhook-style dependency)."""

    kind: Literal["http"] = "http"
    service: str
    publish_path: str = "/events/{channel}"
    observe_path: str | None = "/events/{channel}"
    method: Literal["POST", "PUT"] = "POST"


class EventPlanBinding(_ContextModel):
    plan: EventPlan
    protocol: str = Field(default="http", description="DependencySpec.protocol of the dependency")
    transport: HttpEventTransport | None = None


class SandboxContext(_ContextModel):
    run_id: str
    runtime_id: str
    candidate_hash: str | None = None
    base_urls: dict[str, str] = Field(default_factory=dict, description="service -> sandbox-local base URL")
    databases: dict[str, DatabaseEndpoint] = Field(default_factory=dict)
    actors: dict[str, ActorCredential] = Field(default_factory=dict)
    bodies: dict[str, Any] = Field(default_factory=dict, description="body_ref -> JSON body")
    event_plans: dict[str, EventPlanBinding] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict, description="Variables saved by earlier segments")
    timeout_ms: int = Field(default=120_000, ge=100)
    statement_timeout_ms: int = Field(default=10_000, ge=10)
    max_body_bytes: int = Field(default=256 * 1024, ge=1024)
    max_text_excerpt: int = Field(default=4096, ge=64)
    max_output_bytes: int = Field(default=2 * 1024 * 1024, ge=4096)
