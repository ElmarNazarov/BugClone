# SPDX-License-Identifier: Apache-2.0
"""Declarative base with a deterministic constraint naming convention (stable Alembic diffs)."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from bugclone_api.db.types import UTCDateTime, id_column_type
from bugclone_domain.ids import new_id
from bugclone_domain.models.common import utcnow

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)


def id_pk() -> Mapped[str]:
    return mapped_column(id_column_type(), primary_key=True, default=new_id)


def fk(target: str, *, nullable: bool = False, ondelete: str | None = None, index: bool = True) -> Mapped[str]:
    return mapped_column(id_column_type(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable, index=index)


def created_at_col() -> Mapped[datetime]:
    return mapped_column(UTCDateTime(), nullable=False, default=utcnow)


def updated_at_col() -> Mapped[datetime]:
    return mapped_column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)


def version_col() -> Mapped[int]:
    """Optimistic-locking counter; used as ``version_id_col`` by mappers that declare it."""
    return mapped_column(sa.Integer, nullable=False, default=1)
