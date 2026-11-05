"""Dataset helpers shared by the reproduce, replay and verify-fix workflows (Master §7.3, FR-27..FR-35).

* fixture SQL rendering through ``bugclone_datastores`` (load order from the FK graph);
* root rows of a reduction from the plan's root tables and the oracle variables;
* the reference fixture of the application's manifest (approved fictional data, FR-27) and its
  trigger predicates;
* the canonical hash/size of a fixture (identical to the engine and ``content_hash``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_datastores import get_datastore_adapter
from bugclone_datastores.graph import dependency_groups
from bugclone_domain.errors import BugCloneError, ValidationFailedError
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef, ScopedPredicate
from bugclone_engine.reference import fixture_hash

_TX_LINE = re.compile(r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION|END)\s*;\s*$", re.IGNORECASE)
EMPTY_FIXTURE = Fixture(tables={})


def fixture_digest(fixture: Fixture) -> tuple[str, int]:
    """``(sha256:<hex>, canonical bytes)`` exactly as the engine computes them."""
    digest, size = fixture_hash(fixture)
    return str(digest), int(size)


def strip_transaction_control(sql: str) -> str:
    """Drop whole-line ``BEGIN;``/``COMMIT;`` of a rendered load script.

    ``bugclone_datastores`` renders self-contained transactional scripts, while the runner wraps
    every load in its own single transaction and refuses transaction control (contract gap,
    requested from both packages). Only complete statement lines are removed.
    """
    return "\n".join(line for line in sql.splitlines() if not _TX_LINE.match(line)) + "\n"


def render_fixture_sql(schema: DatasetSchema, fixture: Fixture) -> str:
    """Plain SQL that loads ``fixture`` (validated by the datastore adapter; values never logged)."""
    adapter = get_datastore_adapter(schema.engine)
    groups = [list(group) for group in dependency_groups(schema)]
    return strip_transaction_control(adapter.render_fixture(schema, fixture, groups))


def restrict_to_schema(fixture: Fixture, schema: DatasetSchema) -> Fixture:
    """Keep the tables the live schema knows (reference data may carry extra tables)."""
    names = {t.name for t in schema.tables}
    return Fixture(tables={name: rows for name, rows in fixture.tables.items() if name in names})


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes")) and len(word) > 3:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 1:
        return word[:-1]
    return word


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int | str) and isinstance(b, int | str):
        return str(a) == str(b)
    return False


def derive_roots(
    schema: DatasetSchema, fixture: Fixture, root_tables: Iterable[str], variables: Mapping[str, Any]
) -> list[RowRef]:
    """Rows named by the oracle: a root table's single-column key equal to a variable whose name is
    ``id``, ``<table>_id`` or ``<singular table>_id`` (``order_id = 1042`` -> ``public.orders#1042``)."""
    roots: list[RowRef] = []
    for table_name in root_tables:
        try:
            table = schema.table(table_name)
        except KeyError:
            continue
        if len(table.primary_key) != 1:
            continue
        pk = table.primary_key[0]
        base = table_name.split(".")[-1].lower()
        names = {"id", f"{base}_id", f"{_singular(base)}_id", f"{_singular(base)}id"}
        wanted = [v for k, v in variables.items() if k.lower() in names]
        for row in fixture.tables.get(table_name, []):
            if any(_same_value(row.get(pk), value) for value in wanted):
                ref = RowRef(table=table_name, key=[row.get(pk)])
                if ref not in roots:
                    roots.append(ref)
    return roots


def child_foreign_keys(schema: DatasetSchema, tables: Iterable[str]) -> list[str]:
    """FK names whose parent is one of ``tables`` (children kept by the closure-first candidate)."""
    wanted = set(tables)
    names: list[str] = []
    for table in schema.tables:
        for fk in table.foreign_keys:
            if fk.ref_table in wanted and fk.name not in names:
                names.append(fk.name)
    return names


def sensitive_columns(schema: DatasetSchema, extra: Iterable[str] = ()) -> list[str]:
    cols = [f"{t.name}.{c.name}" for t in schema.tables for c in t.columns if c.sensitive]
    for item in extra:
        if item not in cols:
            cols.append(item)
    return cols


def sensitive_values(schema: DatasetSchema, fixture: Fixture, columns: Iterable[str]) -> list[str]:
    """Distinct string values of sensitive columns (fed to the leak gate, never logged)."""
    wanted: dict[str, set[str]] = {}
    for item in columns:
        table, _, column = item.rpartition(".")
        if table:
            wanted.setdefault(table, set()).add(column)
    values: set[str] = set()
    for table, cols in wanted.items():
        for row in fixture.tables.get(table, []):
            for col in cols:
                value = row.get(col)
                if isinstance(value, str) and len(value) >= 4:
                    values.add(value)
    return sorted(values)


@dataclass(frozen=True)
class ManifestReference:
    """``bugclone.app.yaml`` ``reference`` section: approved fictional data shipped with the source."""

    fixture: Fixture | None
    schema: DatasetSchema | None
    trigger: list[ScopedPredicate]
    seed: int | None
    schema_sql: str | None


def load_manifest_reference(app_dir: Path) -> ManifestReference:
    """Read the app manifest's reference dataset and schema file (paths confined to ``app_dir``)."""
    from bugclone_adapter_sdk.app_manifest import find_app_manifest, load_app_manifest

    try:
        manifest_path = find_app_manifest(app_dir)
    except (OSError, BugCloneError):
        manifest_path = None
    if manifest_path is None:
        return ManifestReference(None, None, [], None, None)
    try:
        manifest = load_app_manifest(manifest_path)
    except Exception as exc:  # AdapterLifecycleError and validation errors are typed by the SDK
        raise ValidationFailedError(
            "bugclone.app.yaml is invalid", details={"error": type(exc).__name__, "message": str(exc)[:300]}
        ) from None
    schema_sql = None
    if manifest.database is not None and manifest.database.schema_sql:
        schema_sql = read_confined_text(app_dir, manifest.database.schema_sql)
    ref = manifest.reference
    if ref is None:
        return ManifestReference(None, None, [], None, schema_sql)
    fixture = Fixture.model_validate_json(read_confined_text(app_dir, ref.fixture))
    schema = DatasetSchema.model_validate_json(read_confined_text(app_dir, ref.dataset_schema))
    trigger: list[ScopedPredicate] = []
    if ref.trigger:
        raw = json.loads(read_confined_text(app_dir, ref.trigger))
        items = raw if isinstance(raw, list) else [raw]
        trigger = [ScopedPredicate.model_validate(item) for item in items]
    return ManifestReference(fixture, schema, trigger, ref.seed, schema_sql)


MAX_TEXT_BYTES = 64 * 1024 * 1024


def read_confined_text(root: Path, relative: str, *, max_bytes: int = MAX_TEXT_BYTES) -> str:
    """Read ``root/relative`` refusing absolute paths, traversal, links and oversized files."""
    if not relative or relative.startswith(("/", "\\")) or "\\" in relative or re.match(r"^[A-Za-z]:", relative):
        raise ValidationFailedError("path must be relative to the application root")
    parts = [p for p in relative.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValidationFailedError("path must stay inside the application root")
    base = root.resolve()
    target = base.joinpath(*parts)
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValidationFailedError("links are not followed inside the application source")
    resolved = target.resolve()
    if base not in resolved.parents:
        raise ValidationFailedError("path escapes the application root")
    if not resolved.is_file():
        raise ValidationFailedError("referenced file does not exist", details={"path": "/".join(parts)[:200]})
    if resolved.stat().st_size > max_bytes:
        raise ValidationFailedError("referenced file is too large", details={"path": "/".join(parts)[:200]})
    return resolved.read_text(encoding="utf-8")


def read_optional(root: Path, relative: str | None) -> str | None:
    if not relative:
        return None
    try:
        return read_confined_text(root, relative)
    except ValidationFailedError:
        return None


def load_openapi(app_dir: Path, relative: str | None) -> dict[str, Any] | None:
    text = read_optional(app_dir, relative)
    if text is None:
        return None
    try:
        if relative and relative.endswith((".yaml", ".yml")):
            import yaml

            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
    except (ValueError, ImportError):
        return None
    return data if isinstance(data, dict) else None
