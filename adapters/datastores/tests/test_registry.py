# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import importlib.util

import pytest

from bugclone_datastores import (
    MongoAdapter,
    MySQLAdapter,
    PostgresAdapter,
    SQLiteAdapter,
    canonical_engine,
    get_datastore_adapter,
    list_datastore_adapters,
    live,
)
from bugclone_datastores.live import split_sql_script
from bugclone_datastores.sqlexpr import Dialect
from bugclone_domain.enums import ErrorCode, SupportLevel
from bugclone_domain.errors import BackendUnavailableError, UnsupportedError, ValidationFailedError
from bugclone_domain.protocols import DatastoreAdapter


@pytest.mark.req("FR-27", "FP-01")
@pytest.mark.parametrize(
    ("engine", "cls"),
    [
        ("postgresql", PostgresAdapter),
        ("postgres", PostgresAdapter),
        ("PG", PostgresAdapter),
        ("mysql", MySQLAdapter),
        ("sqlite", SQLiteAdapter),
        ("sqlite3", SQLiteAdapter),
        ("mongodb", MongoAdapter),
        ("mongo", MongoAdapter),
    ],
)
def test_get_datastore_adapter(engine: str, cls: type) -> None:
    adapter = get_datastore_adapter(engine)
    assert isinstance(adapter, cls)
    assert isinstance(adapter, DatastoreAdapter)
    assert adapter.manifest.kind == "datastore"


@pytest.mark.req("FP-01")
@pytest.mark.parametrize("engine", ["oracle", "mariadb", "redis", ""])
def test_unknown_engines_are_typed_unsupported(engine: str) -> None:
    with pytest.raises(UnsupportedError) as err:
        get_datastore_adapter(engine)
    assert err.value.code == ErrorCode.UNSUPPORTED_PROFILE
    assert "remediation" in err.value.details
    assert err.value.details["supported"] == ["mongodb", "mysql", "postgresql", "sqlite"]


@pytest.mark.req("FP-01")
def test_options_are_forwarded_and_manifests_listed() -> None:
    assert get_datastore_adapter("mysql", database="sandbox").database == "sandbox"
    assert get_datastore_adapter("mongodb", sample_size=10).sample_size == 10
    assert canonical_engine(" Postgres ") == "postgresql"
    manifests = list_datastore_adapters()
    assert [m.name for m in manifests] == ["mongodb", "mysql", "postgresql", "sqlite"]
    assert all(m.trusted and m.tested_versions and m.supported_features for m in manifests)


@pytest.mark.req("FP-01")
def test_missing_driver_is_reported_as_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.util.find_spec

    def fake_find_spec(name: str, *args: object) -> object:
        return None if name == "pymongo" else real(name, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    reports = {r.component: r for r in live.driver_capabilities()}
    blocked = reports["datastores.driver.pymongo"]
    assert blocked.level is SupportLevel.BLOCKED
    assert blocked.remediation and "bugclone-datastores[live]" in blocked.remediation

    def failing_import(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(live.importlib, "import_module", failing_import)
    with pytest.raises(BackendUnavailableError) as err:
        live.mongo_schema_dump(object())
    assert err.value.details["driver"] == "pymongo"


@pytest.mark.req("FT-02")
def test_split_sql_script_respects_strings_and_comments() -> None:
    script = "-- head; comment\nINSERT INTO t VALUES ('a;b');\n/* x; y */ UPDATE t SET v = 'c' WHERE id = 1;\n-- tail\n"
    assert split_sql_script(script, Dialect.MYSQL) == [
        "-- head; comment\nINSERT INTO t VALUES ('a;b')",
        "/* x; y */ UPDATE t SET v = 'c' WHERE id = 1",
    ]
    preamble = "SET SESSION sql_mode = IF(@@SESSION.sql_mode = '', 'A', CONCAT(@@SESSION.sql_mode, ',A'));\nSET @x = 1;"
    assert len(split_sql_script(preamble, Dialect.MYSQL)) == 2
    with pytest.raises(ValidationFailedError):
        split_sql_script("SELECT 'unterminated", Dialect.MYSQL)


@pytest.mark.req("FT-02")
@pytest.mark.parametrize("dialect", [Dialect.MYSQL, Dialect.POSTGRES, Dialect.SQLITE])
@pytest.mark.parametrize("tail", ["-- trailing note\n", "-- no newline at end", "/* closing block */", "\n\n  \n"])
def test_split_sql_script_drops_a_trailing_comment_only_statement(dialect: Dialect, tail: str) -> None:
    """Regression for 0bfd6f61133f: the end-of-input token counted as code, so a comment after the last ``;``
    became a comment-only statement that the driver then executed."""
    assert split_sql_script("INSERT INTO t VALUES (1);\nUPDATE t SET v = 2;\n" + tail, dialect) == [
        "INSERT INTO t VALUES (1)",
        "UPDATE t SET v = 2",
    ]
    assert split_sql_script("-- only a comment\n", dialect) == []
