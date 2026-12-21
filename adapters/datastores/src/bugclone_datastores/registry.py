# SPDX-License-Identifier: Apache-2.0
"""Engine name -> adapter factory (``get_datastore_adapter``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from bugclone_datastores.mongodb import MONGO_MANIFEST, MongoAdapter
from bugclone_datastores.mysql import MYSQL_MANIFEST, MySQLAdapter
from bugclone_datastores.postgres import PG_MANIFEST, PostgresAdapter
from bugclone_datastores.sqlite import SQLITE_MANIFEST, SQLiteAdapter
from bugclone_domain.errors import UnsupportedError
from bugclone_domain.models.platform import AdapterManifest

DatastoreAdapterType = PostgresAdapter | MySQLAdapter | SQLiteAdapter | MongoAdapter

_FACTORIES: dict[str, Callable[..., DatastoreAdapterType]] = {
    "postgresql": PostgresAdapter,
    "mysql": MySQLAdapter,
    "sqlite": SQLiteAdapter,
    "mongodb": MongoAdapter,
}
_ALIASES = {
    "postgres": "postgresql",
    "pg": "postgresql",
    "pgsql": "postgresql",
    "mariadb": None,  # explicitly not supported: different catalog and CHECK semantics
    "mysql8": "mysql",
    "sqlite3": "sqlite",
    "mongo": "mongodb",
}
_MANIFESTS: dict[str, AdapterManifest] = {
    "postgresql": PG_MANIFEST,
    "mysql": MYSQL_MANIFEST,
    "sqlite": SQLITE_MANIFEST,
    "mongodb": MONGO_MANIFEST,
}


def canonical_engine(engine: str) -> str:
    """Normalize an engine name; unknown engines raise :class:`UnsupportedError` with remediation."""
    key = engine.strip().lower()
    if key in _FACTORIES:
        return key
    if key in _ALIASES and _ALIASES[key] is not None:
        return _ALIASES[key]  # type: ignore[return-value]
    raise UnsupportedError(
        "no datastore adapter for this engine",
        details={
            "engine": key[:64],
            "supported": sorted(_FACTORIES),
            "remediation": "use one of the supported engines or provide fixture SQL for a supported engine",
        },
    )


def get_datastore_adapter(engine: str, **options: Any) -> DatastoreAdapterType:
    """Return a fresh adapter for ``postgresql | mysql | sqlite | mongodb`` (aliases accepted)."""
    return _FACTORIES[canonical_engine(engine)](**options)


def list_datastore_adapters() -> list[AdapterManifest]:
    """Manifests of every built-in datastore adapter, sorted by name."""
    return [_MANIFESTS[name] for name in sorted(_MANIFESTS)]
