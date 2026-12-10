# bugclone-datastores

Datastore adapters for BugClone. Each adapter turns a database catalog into the engine-neutral
`DatasetSchema` IR (`bugclone_domain.models.dataset`). It also renders a validated `Fixture` into a
load script that keeps every constraint, and it produces the reset/dump steps that return a sandbox
to a clean schema. The adapters do no I/O. They emit queries and scripts and parse results. The
runner executes them inside the sandbox containers. The optional helpers in `live.py` run the same
queries and scripts through asyncpg, aiomysql or pymongo, for tooling and tests.

Engines: PostgreSQL (tested on 16), MySQL 8 (tested on 8.4), SQLite (≥ 3.38, stdlib) and MongoDB
(tested on 7.0).

## Public API

```python
from bugclone_datastores import get_datastore_adapter, list_datastore_adapters

adapter = get_datastore_adapter("postgresql")  # aliases: postgres, pg, mysql8, sqlite3, mongo
sql = adapter.introspection_query()  # one read-only statement / mongosh script
schema = adapter.schema_from_introspection(rows)  # -> DatasetSchema
script = adapter.render_fixture(schema, fixture, load_order)  # load_order = engine SCC groups
body = adapter.render_fixture_statements(schema, fixture, load_order)  # runner-safe (PostgreSQL)
```

Every adapter implements `bugclone_domain.protocols.DatastoreAdapter` (`manifest`,
`introspection_query`, `schema_from_introspection`, `render_fixture`). An unknown engine raises
`UnsupportedError` (`UNSUPPORTED_PROFILE`), and its `details` give remediation text.

`render_fixture` returns a self-contained script with its own transaction and session settings.
`render_fixture_statements` is the runner-safe form for executors that own the transaction and
refuse `BEGIN`/`COMMIT`/`SET` in fixture text, such as the BugClone runner (Decision 16).

| Module | Engine-specific extras |
| --- | --- |
| `postgres` | `PostgresAdapter.reset_sql(schema_sql, schemas=("public",))` → `DROP SCHEMA … CASCADE; CREATE SCHEMA …; <schema_sql>`; `pg_dump_schema_argv(database=, user=, schemas=)` (`--schema-only`); `psql_argv(database=, user=, command=None)` |
| `mysql` | `MySQLAdapter(database=)`, `.reset_sql(schema_sql)` (drop/create database, `USE`), `mysqldump_schema_argv()` (`--no-data`; password only via `MYSQL_PWD`), `mysql_argv()`, `unescape_check_clause()` |
| `sqlite` | `SQLiteAdapter.reset_sql(schema_sql, drop_tables=)`, `introspect_file`, `clone_database` (read-only source, backup API, WAL-safe), `create_database` (clean reset), `checkpoint`, `apply_script` (runs `foreign_key_check` and `integrity_check` afterwards) |
| `mongodb` | `MongoAdapter(database=, sample_size=, infer_references=, relationship_hints=)`, `.render_fixture_plan()` (canonical-EJSON insertMany plan), `.schema_dump_script()`, `.reset_document()`, `.reset_script()`, `mongosh_argv()`, `is_inferred_reference()` |
| `live` | `driver_capabilities()` (`CapabilityReport` per driver; a missing driver is `blocked` with remediation), `introspect_postgres`, `execute_postgres_script`, `introspect_mysql`, `execute_mysql_script`, `introspect_mongo`, `mongo_schema_dump`, `apply_mongo_reset`, `apply_mongo_fixture`, `split_sql_script` |
| `graph` / `loadplan` | `dependency_groups` (SCCs, parents first), `strongly_connected_components`, `plan_load` (row-level ordering, cycle breaking) |
| `checks` / `sqlexpr` | CHECK text → predicate DSL (`parse_check_predicate`, `build_check_constraint`), `predicate_to_sql`, a dialect-aware tokenizer and parser |
| `errors` | `UnsupportedConstraintError` (`UNSUPPORTED_CONSTRAINT`), `IntrospectionFormatError` (`SCHEMA_MISMATCH`), `FixtureValueError` (`VALIDATION_FAILED`; details hold positions only, never values) |

Install the drivers for `live.py` with `uv pip install 'bugclone-datastores[live]'`. They are already
in this package's dev group.

## Decisions

1. **Introspection returns one JSON document.** Each engine uses one read-only statement (PostgreSQL:
   a `WITH … SELECT json_build_object(...)` over `pg_catalog`; MySQL: `JSON_OBJECT` over
   `information_schema`; SQLite: `json_object` over `sqlite_master` and the PRAGMA table-valued
   functions) that returns a single row with the column `bugclone_introspection`. The document has a
   version tag (`bugclone.<engine>-introspection.v1`). `schema_from_introspection` accepts the row
   list, a bare document or the JSON text, and rejects any other format with `SCHEMA_MISMATCH`.
2. **Table names.**
   * PostgreSQL uses `schema.table`.
   * MySQL uses `database.table`, but scripts use bare names, so they load into the database of the
     connection.
   * SQLite uses `main.table`.
   * MongoDB uses `database.collection`, and its scripts run on the database of the connection.
   * Output is sorted by name, so `schema_hash()` is reproducible.
3. **`default_literal` conventions.**
   * Plain literals stay as values (`"EU"`, `0`, `False`).
   * PostgreSQL identity columns: `{"identity": "always"|"by_default", "sequence": "s.seq"}`.
   * PostgreSQL serial columns: `{"sequence": "s.seq"}`.
   * MySQL: `{"auto_increment": true}`.
   * SQLite rowid alias: `{"rowid_alias": true, "autoincrement": bool}`.
   * Expression and generated defaults: `{"expression": "<sql>"}`.
   * MongoDB `_id` of type ObjectId: `default="expression"`, `{"expression": "ObjectId()"}`.
4. **CHECKs are translated conservatively.** An expression becomes a DSL predicate only when the
   meaning is unchanged:
   * casts are dropped only when they keep the value;
   * `LIKE` is translated only on PostgreSQL, where it is case-sensitive;
   * `GLOB` is translated only on SQLite;
   * `regexp_like(x, p, 'c')` is translated only on MySQL;
   * `ILIKE`, MySQL `REGEXP` and functions such as `upper()` are not translated.

   Anything else is kept as `CheckConstraint(supported=False)` with its original text, so later
   steps see it as blocked, never as silently true. PostgreSQL domain CHECKs are attached to the
   column as `<column>:<constraint>`, using the `VALUE` placeholder.
5. **Load order and cycles.** Fixture rows are ordered at row level inside each SCC group:
   * A non-deferrable cycle with a nullable FK is broken by inserting NULL and running an `UPDATE`.
     The row must have a PK or unique key outside the nulled columns.
   * PostgreSQL uses `SET CONSTRAINTS ALL DEFERRED` when deferrable FKs need it. A NOT NULL,
     non-deferrable cycle raises `UnsupportedConstraintError` (FR-28).
   * MySQL has no deferral. Only for such a group it uses `SET SESSION foreign_key_checks = 0`, and
     then checks every FK of the group for orphans inside the same transaction. The check uses a
     temporary table whose `CHECK (orphans = 0)` makes the script fail. `execute_mysql_script` turns
     `foreign_key_checks` back on even after a failure.
   * SQLite uses `PRAGMA defer_foreign_keys = ON`, so every FK is checked at `COMMIT`.
   * MongoDB enforces no references, so its references are modelled as deferrable. The adapter
     checks them itself when it renders the fixture (`fk_violation`).
6. **Identity and auto-increment after a load.**
   * PostgreSQL: `setval` on every identity and serial sequence, computed from `max(column)` (or
     from the sequence start when the table is empty).
   * MySQL: `ALTER TABLE … AUTO_INCREMENT = max+1` after `COMMIT`, because DDL commits implicitly.
   * SQLite: the rowid and `sqlite_sequence` move on by themselves.
7. **Generated columns are never written.** The database computes them, and the script header lists
   the fixture values that were skipped.
8. **How values are encoded.**
   * Numbers, dates and times are written as strings, because floats are not allowed in fixtures.
   * Binary values are `\x` hex.
   * Timestamps with a zone are converted to UTC. MySQL sessions run with `time_zone = '+00:00'`.
   * More than 6 fractional digits is rejected (`precision_loss`), because `fromisoformat` would
     truncate them silently. MongoDB dates must be whole milliseconds.
   * NUL characters are rejected on PostgreSQL, which cannot store them. MySQL writes them as hex
     with `_utf8mb4`. SQLite writes them as `CAST(X'..' AS TEXT)`. MongoDB stores them unchanged.
   * MySQL strings that contain a backslash or control characters are written as
     `_utf8mb4 X'..'`, so the result does not depend on `NO_BACKSLASH_ESCAPES`.
     `NO_AUTO_VALUE_ON_ZERO` is enabled so that a fixture id of 0 is kept.
9. **MySQL `CHECK_CLAUSE`.** `information_schema` escapes quotes once. The adapter removes that one
   level (`unescape_check_clause`) before parsing.
10. **Sensitive columns.** `Column.sensitive` is set by a conservative name heuristic (email, phone,
    password, token, address, names, salary, …) and can be turned off with `detect_sensitive=False`.
11. **MongoDB inference.**
    * The sample is the first `sample_size` documents by `_id`, not `$sample`, so results repeat.
    * The server aggregates the sample and returns only `(field, BSON type, count)`. No document
      value leaves the server.
    * Types from `$jsonSchema` win over sampled types. These keywords become predicates:
      `required`, `bsonType`/`type`, `enum`, `minimum`/`maximum` (including the draft-4 exclusive
      flags), `minLength`/`maxLength` and `pattern`.
    * Simple query validators (`$eq/$ne/$gt/$gte/$lt/$lte/$in/$nin/$regex/$exists/$type`) are also
      translated. Everything else (`$expr`, nested `properties`, `items`, …) is kept as an
      unsupported check, which blocks (FT-03).
    * A non-sparse unique index makes its fields NOT NULL, because MongoDB allows only one document
      without the field.
    * References inferred from `*_id` / `*Id` names are named `inferred:<coll>.<field>`. They need a
      target collection whose name matches the prefix (singular, `s`, `es` or `ies` forms) and whose
      `_id` type is the same. Explicit hints are named `hint:<coll>.<field>`.
12. **MongoDB fixtures.**
    * Documents are canonical Extended JSON, run through ordered `insertMany`.
    * Values in `object_id` columns that are not ObjectIds map to `sha256`-derived ObjectIds. The
      map is returned in `object_id_map`. A missing `_id` gets a deterministic ObjectId.
    * The mongosh script embeds the same plan and calls `EJSON.parse(..., {relaxed: false})`, so
      int32, int64, double and decimal types survive.
13. **Resets.**
    * PostgreSQL drops and recreates the schemas, then applies `pg_dump --schema-only`. pg_dump 16
      prints `\restrict` meta-commands, so the reset must run through `psql`, and
      `execute_postgres_script` refuses meta-commands.
    * MySQL drops and recreates the database, then applies `mysqldump --no-data`. A dump with
      triggers or routines needs the `mysql` client because of `DELIMITER`.
    * SQLite prefers a brand-new file (`create_database`). The `reset_sql` form drops the tables.
    * MongoDB runs `dropDatabase`, then recreates collections with their options (validators,
      collation, capped), their indexes and their views, with views ordered by dependency.
14. **SQLite source immutability (FP-04).** The source is opened with `mode=ro` and copied with
    the backup API, which also copies WAL content that has not been checkpointed. The clone is
    switched to `journal_mode = DELETE`. Helpers refuse to overwrite existing files.
15. **MariaDB is reported as unsupported**, not aliased to MySQL. Its catalog and CHECK semantics
    are different.
16. **Runner-safe rendering (`render_fixture_statements`).** It emits the same INSERT/UPDATE
    statements as `render_fixture` and the post-load statements that are valid inside a
    transaction (PostgreSQL `setval`), with no `BEGIN`/`COMMIT` and no `SET`/`PRAGMA`. The
    executor must run the script in ONE transaction with deferred constraints and the engine's
    default string semantics. The BugClone runner does exactly that (`psql --single-transaction`
    after `SET CONSTRAINTS ALL DEFERRED`). Only PostgreSQL offers it (`runner_safe = True`):
    MySQL loads depend on the session time zone, SQL mode and foreign-key toggles, and SQLite
    needs `PRAGMA defer_foreign_keys`, so both raise `UnsupportedError` with remediation. A load
    plan that would switch foreign-key checks off raises `UnsupportedConstraintError`.

## Contract gaps

Shared contracts that are missing or too loose. They are defined locally for now and could be
promoted into `bugclone-domain`:

1. `ForeignKey` has no provenance field (declared / inferred / hinted). Inferred MongoDB references
   are marked by a name prefix (`inferred:` / `hint:`) and `is_inferred_reference()`.
2. `Column.default_literal` is `Any`. The metadata dicts in Decision 3 should become a typed model.
3. `bugclone_domain.errors` has no class for `ErrorCode.UNSUPPORTED_CONSTRAINT`. The local
   `UnsupportedConstraintError` fills the gap.
4. `DatastoreAdapter` has no reset or schema-dump methods. The adapters add `reset_sql` (SQL
   engines), `schema_dump_script` / `reset_script` / `reset_document` (MongoDB) and argv helpers.
   The runner still needs to know which client runs each engine's scripts (`psql`, `mysql`,
   `mongosh`).
5. The `rows: list[dict]` shape of `schema_from_introspection` is not specified. The adapters return
   and accept a single-row JSON document (Decision 1).
6. `CheckConstraint` cannot express that a check is not enforced. MySQL `NOT ENFORCED` checks are
   skipped, MongoDB `validationLevel: off` validators are skipped with a note, and warn-only
   validators are kept with a note.
7. The IR cannot express collation or case-insensitive uniqueness (citext, MySQL `_ci` collations,
   MongoDB index collations). These only appear as notes or `db_type`.
8. `Fixture` values have no MongoDB-native types. Nested documents are JSON text in `json` columns,
   and ObjectIds are strings.
9. `StoreSpec.engine` allows `redis`, but `DatasetSchema.engine` does not. Redis is a key/value
   dependency rather than a relational or document dataset, so it has no adapter here. Its seed
   model is `bugclone_dependencies.redis_adapter.RedisFixture` (`bugclone.redis-fixture.v1`), and
   the runner loads it with `load_seed_plan` in the `redis_commands` or `fixture_json` format
   (FP-13).

## Known limitations

* **PostgreSQL.** These are reported in `Table.unsupported` / `DatasetSchema.unsupported` but not
  modelled: exclusion constraints, partial and expression unique indexes, `NULLS NOT DISTINCT`,
  `MATCH FULL`, triggers, rules, RLS policies, partitioning, inheritance, foreign tables,
  materialized views, extensions other than plpgsql and event triggers. Partitions are skipped.
  Arrays, ranges and composite types map to `other`.
* **MySQL.**
  * With `_ci` collations, `UNIQUE` is stricter than the IR says.
  * These are listed in notes only: `ON UPDATE CURRENT_TIMESTAMP`, prefix and functional unique
    indexes, and non-InnoDB tables.
  * `SET`, spatial and bit types map to `other`, and an unsigned `BIGINT` becomes `numeric(20,0)`.
* **SQLite.** `LIKE` checks stay unsupported because they are case-insensitive. `predicate_to_sql`
  cannot render a regex for SQLite. Virtual tables are unsupported. Attached databases are rejected.
* **MongoDB.**
  * A standalone server has no transactions, so a failed load can leave partial data behind. Reset
    before every load, as the runner does.
  * Arrays of references (`*_ids`) are not modelled.
  * Fields that appear neither in the sample nor in the validator are unknown.
  * mongosh reads int32 and double values in validators as JS numbers, so a reset through mongosh
    may store a `1.0` bound as `1`. The pymongo path keeps exact types.
* System and extension-owned objects are excluded from introspection by design.

## Tests

```bash
uv run pytest adapters/datastores/tests -m "not docker"   # unit + property tests (recorded catalogs, SQLite)
uv run pytest adapters/datastores/tests -m docker         # postgres:16-alpine, mysql:8.4, mongo:7.0
```

The Docker tests publish random loopback ports (`127.0.0.1::<port>`). Containers are named
`bctest-ds-*` and are always removed. Each test gets its own database. The tests skip cleanly when
Docker or an image is not available. Recorded catalog documents in `tests/data/` come from the
fictional schemas next to them (`pg_schema.sql`, `mysql_schema.sql`, `sqlite_schema.sql`), and the
Docker tests check that a live introspection still matches them.
