# SPDX-License-Identifier: Apache-2.0
"""Metadata database: declarative ``Base``, all models, engine/session helpers and migrations.

Importable without the web app (workers use it directly)::

    from bugclone_api.db import Database, init_db, models
    db = Database(url); await init_db(db.engine)
    async with db.transaction() as session: ...
"""

from __future__ import annotations

from bugclone_api.db import models
from bugclone_api.db.base import Base
from bugclone_api.db.migrate import current_revision, head_revision, init_db, is_up_to_date, upgrade
from bugclone_api.db.session import Database, get_session, is_sqlite_url, make_engine, make_session_factory

__all__ = [
    "Base",
    "Database",
    "current_revision",
    "get_session",
    "head_revision",
    "init_db",
    "is_sqlite_url",
    "is_up_to_date",
    "make_engine",
    "make_session_factory",
    "models",
    "upgrade",
]
