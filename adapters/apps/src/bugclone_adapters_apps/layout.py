# SPDX-License-Identifier: Apache-2.0
"""Intermediate, mutable description of an app built by heuristics before it becomes an AppSpec."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bugclone_domain.models.app import HealthcheckKind, HealthSpec, ServiceRole, ServiceSpec

ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

# Default images for databases synthesized from framework conventions (pinned tags, never latest).
POSTGRES_IMAGE = "postgres:17.5-alpine"

# image name prefix -> (role, engine, default port, health kind)
KNOWN_IMAGES: tuple[tuple[str, ServiceRole, str | None, int | None, HealthcheckKind], ...] = (
    ("postgis/postgis", ServiceRole.TARGET_DATABASE, "postgresql", 5432, HealthcheckKind.PG_READY),
    ("postgres", ServiceRole.TARGET_DATABASE, "postgresql", 5432, HealthcheckKind.PG_READY),
    ("mysql", ServiceRole.TARGET_DATABASE, "mysql", 3306, HealthcheckKind.MYSQL_READY),
    ("mariadb", ServiceRole.TARGET_DATABASE, "mysql", 3306, HealthcheckKind.MYSQL_READY),
    ("mongo", ServiceRole.TARGET_DATABASE, "mongodb", 27017, HealthcheckKind.MONGO_READY),
    ("redis", ServiceRole.CACHE, None, 6379, HealthcheckKind.REDIS_READY),
    ("valkey/valkey", ServiceRole.CACHE, None, 6379, HealthcheckKind.REDIS_READY),
    ("memcached", ServiceRole.CACHE, None, 11211, HealthcheckKind.TCP_READY),
    ("rabbitmq", ServiceRole.BROKER, None, 5672, HealthcheckKind.TCP_READY),
    ("bitnami/kafka", ServiceRole.BROKER, None, 9092, HealthcheckKind.TCP_READY),
    ("apache/kafka", ServiceRole.BROKER, None, 9092, HealthcheckKind.TCP_READY),
    ("redpandadata/redpanda", ServiceRole.BROKER, None, 9092, HealthcheckKind.TCP_READY),
    ("nats", ServiceRole.BROKER, None, 4222, HealthcheckKind.TCP_READY),
    ("mailhog/mailhog", ServiceRole.MOCK, None, 8025, HealthcheckKind.TCP_READY),
    ("axllent/mailpit", ServiceRole.MOCK, None, 8025, HealthcheckKind.TCP_READY),
    ("wiremock/wiremock", ServiceRole.MOCK, None, 8080, HealthcheckKind.HTTP_READY),
)


def image_repository(image: str) -> str:
    """``registry:5000/library/postgres:17@sha256:..`` -> ``postgres``-style repository path."""
    name = image.split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        name = name[: len(name) - len(last)] + last.split(":", 1)[0]
    parts = name.split("/")
    if len(parts) > 1 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        parts = parts[1:]
    if parts and parts[0] == "library":
        parts = parts[1:]
    return "/".join(parts).lower()


def classify_image(image: str) -> tuple[ServiceRole, str | None, int | None, HealthcheckKind] | None:
    repo = image_repository(image)
    for prefix, role, engine, port, kind in KNOWN_IMAGES:
        if repo == prefix or repo.startswith(prefix + "-") or repo.rsplit("/", 1)[-1] == prefix:
            return role, engine, port, kind
    return None


def engine_of(service: ServiceSpec) -> str | None:
    """Database engine of a service, from its readiness probe or its image."""
    by_health = {
        HealthcheckKind.PG_READY: "postgresql",
        HealthcheckKind.MYSQL_READY: "mysql",
        HealthcheckKind.MONGO_READY: "mongodb",
    }
    if service.healthcheck.kind in by_health:
        return by_health[service.healthcheck.kind]
    if service.image:
        known = classify_image(service.image)
        if known is not None:
            return known[1]
    return None


@dataclass
class Layout:
    services: list[ServiceSpec] = field(default_factory=list)
    database_service: str | None = None
    api_service: str | None = None
    ui_service: str | None = None
    openapi_path: str | None = None
    schema_sql_path: str | None = None
    notes: list[str] = field(default_factory=list)
    explicit_health: set[str] = field(default_factory=set)

    def service(self, name: str | None) -> ServiceSpec | None:
        return next((s for s in self.services if s.name == name), None)

    def replace(self, updated: ServiceSpec) -> None:
        self.services = [updated if s.name == updated.name else s for s in self.services]

    def note(self, message: str) -> None:
        if message not in self.notes:
            self.notes.append(message)

    def first(self, role: ServiceRole) -> str | None:
        return next((s.name for s in self.services if s.role == role), None)

    def resolve_roles(self) -> None:
        self.database_service = self.database_service or self.first(ServiceRole.TARGET_DATABASE)
        self.api_service = self.api_service or self.first(ServiceRole.BACKEND)
        self.ui_service = self.ui_service or self.first(ServiceRole.FRONTEND)


def http_health(path: str, port: int | None) -> HealthSpec:
    return HealthSpec(kind=HealthcheckKind.HTTP_READY, path=path, port=port)


def tcp_health(port: int | None) -> HealthSpec:
    if port is None:
        return HealthSpec(kind=HealthcheckKind.NONE)
    return HealthSpec(kind=HealthcheckKind.TCP_READY, port=port)
