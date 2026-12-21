# SPDX-License-Identifier: Apache-2.0
"""Principals, credentials, projects, memberships and HTTP idempotency records (§6.1, §10)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from bugclone_api.db.base import Base, created_at_col, fk, id_pk, updated_at_col, version_col
from bugclone_api.db.types import JSONType, StrEnumType, UTCDateTime, id_column_type
from bugclone_domain.enums import PrincipalKind, ProjectStatus, Role, RunProfile


class Principal(Base):
    """Users (human, local or OIDC) and service principals (agents, CI, workers). Spec table ``users``."""

    __tablename__ = "principals"

    id: Mapped[str] = id_pk()
    kind: Mapped[PrincipalKind] = mapped_column(StrEnumType(PrincipalKind, 16), nullable=False)
    subject: Mapped[str] = mapped_column(sa.String(300), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    system_roles: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    is_bootstrap_admin: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class ServiceToken(Base):
    """Bearer credentials. Only a SHA-256 digest is stored; the plaintext is shown exactly once."""

    __tablename__ = "service_tokens"

    id: Mapped[str] = id_pk()
    principal_id: Mapped[str] = fk("principals.id")
    name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    token_digest: Mapped[str] = mapped_column(sa.String(64), nullable=False, unique=True)
    token_prefix: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    project_ids: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    is_bootstrap: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = id_pk()
    slug: Mapped[str] = mapped_column(sa.String(63), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    profile: Mapped[RunProfile] = mapped_column(StrEnumType(RunProfile, 32), nullable=False)
    policy_version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    policy: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    owner_id: Mapped[str] = fk("principals.id")
    status: Mapped[ProjectStatus] = mapped_column(StrEnumType(ProjectStatus, 16), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (sa.UniqueConstraint("project_id", "principal_id"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id")
    principal_id: Mapped[str] = fk("principals.id")
    role: Mapped[Role] = mapped_column(StrEnumType(Role, 16), nullable=False)
    additional_scopes: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    created_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class IdempotencyRecord(Base):
    """Stored responses for the ``Idempotency-Key`` header (per credential scope)."""

    __tablename__ = "idempotency_records"
    __table_args__ = (sa.UniqueConstraint("scope_key", "idem_key"),)

    id: Mapped[str] = id_pk()
    scope_key: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    idem_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    method: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    path: Mapped[str] = mapped_column(sa.String(500), nullable=False)
    request_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    state: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    response_status: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    response_headers: Mapped[dict[str, str] | None] = mapped_column(JSONType, nullable=True)
    response_body: Mapped[bytes | None] = mapped_column(sa.LargeBinary, nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
