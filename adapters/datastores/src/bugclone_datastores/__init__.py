# SPDX-License-Identifier: Apache-2.0
"""BugClone datastore adapters: catalog introspection -> ``DatasetSchema``, fixture -> load script, reset.

Public entry point: :func:`get_datastore_adapter` (``postgresql | mysql | sqlite | mongodb``).
Every adapter implements :class:`bugclone_domain.protocols.DatastoreAdapter`.
"""

from bugclone_datastores.errors import FixtureValueError, IntrospectionFormatError, UnsupportedConstraintError
from bugclone_datastores.graph import dependency_groups, strongly_connected_components
from bugclone_datastores.mongodb import MongoAdapter, is_inferred_reference, mongosh_argv
from bugclone_datastores.mysql import MySQLAdapter, mysql_argv, mysqldump_schema_argv
from bugclone_datastores.postgres import PostgresAdapter, pg_dump_schema_argv, psql_argv
from bugclone_datastores.registry import (
    DatastoreAdapterType,
    canonical_engine,
    get_datastore_adapter,
    list_datastore_adapters,
)
from bugclone_datastores.sqlite import SQLiteAdapter

__all__ = [
    "DatastoreAdapterType",
    "FixtureValueError",
    "IntrospectionFormatError",
    "MongoAdapter",
    "MySQLAdapter",
    "PostgresAdapter",
    "SQLiteAdapter",
    "UnsupportedConstraintError",
    "canonical_engine",
    "dependency_groups",
    "get_datastore_adapter",
    "is_inferred_reference",
    "list_datastore_adapters",
    "mongosh_argv",
    "mysql_argv",
    "mysqldump_schema_argv",
    "pg_dump_schema_argv",
    "psql_argv",
    "strongly_connected_components",
]
