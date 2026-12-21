# SPDX-License-Identifier: Apache-2.0
"""App conventions read from the approved source snapshot (data only, never executed).

* ``bugclone.app.yaml`` (guide §6): ``adapter``, ``services``, ``openapi``/``openapi_path``,
  ``schema``/``schema_path``, ``synthetic_accounts`` and - as an analysis extension recorded under
  "Contract gaps" - ``oracle_commands`` (approved argv for command oracles such as pytest).
* ``openapi.json`` / ``openapi.yaml`` and ``schema.sql`` at conventional locations.

All paths are resolved inside the snapshot; traversal and oversized files are refused.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from pydantic import ValidationError

from bugclone_domain.models.app import AppSpec, ServiceRole
from bugclone_domain.models.oracle import ApprovedCommand

MAX_DOC_BYTES = 4 * 1024 * 1024
MANIFEST_NAMES = ("bugclone.app.yaml", "bugclone.app.yml")
OPENAPI_NAMES = ("openapi.json", "openapi.yaml", "openapi.yml", "docs/openapi.json", "api/openapi.json")
SCHEMA_NAMES = ("schema.sql", "db/schema.sql", "sql/schema.sql", "database/schema.sql")


def safe_child(root: Path, relative: str) -> Path | None:
    """Resolve ``relative`` inside ``root``; ``None`` for absolute paths, traversal or symlink escapes."""
    rel = PurePosixPath(relative.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        return None
    candidate = (root / Path(*rel.parts)).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_DOC_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def load_structured(path: Path) -> Any:
    text = _read_text(path)
    if text is None:
        return None
    try:
        if path.suffix.lower() == ".json":
            return json.loads(text)
        return yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError, RecursionError):
        return None


@dataclass(slots=True)
class AppConventions:
    manifest: dict[str, Any] = field(default_factory=dict)
    openapi: dict[str, Any] | None = None
    openapi_source: str | None = None
    schema_sql: str | None = None
    schema_source: str | None = None
    accounts: list[str] = field(default_factory=list)
    commands: list[ApprovedCommand] = field(default_factory=list)
    command_descriptions: dict[str, str] = field(default_factory=dict)
    api_service: str = "api"
    db_service: str = "db"
    warnings: list[str] = field(default_factory=list)


def _first_existing(root: Path, names: list[str]) -> tuple[Path, str] | None:
    for name in names:
        path = safe_child(root, name)
        if path is not None:
            return path, name
    return None


def load_conventions(
    source_dir: Path | None, app_spec: AppSpec | None, openapi: dict[str, Any] | None
) -> AppConventions:
    conv = AppConventions()
    if openapi is not None:
        conv.openapi, conv.openapi_source = openapi, "request"
    root = Path(source_dir) if source_dir is not None else None
    if root is not None and root.is_dir():
        found = _first_existing(root, list(MANIFEST_NAMES))
        if found is not None:
            data = load_structured(found[0])
            if isinstance(data, dict):
                conv.manifest = data
            else:
                conv.warnings.append(f"{found[1]} could not be parsed; ignored")
        if conv.openapi is None:
            names = [
                n for n in (app_spec.openapi_path if app_spec else None, _manifest_path(conv.manifest, "openapi")) if n
            ]
            found = _first_existing(root, [*names, *OPENAPI_NAMES])
            if found is not None:
                doc = load_structured(found[0])
                if isinstance(doc, dict) and isinstance(doc.get("paths"), dict):
                    conv.openapi, conv.openapi_source = doc, found[1]
        names = [
            n for n in (app_spec.schema_sql_path if app_spec else None, _manifest_path(conv.manifest, "schema")) if n
        ]
        found = _first_existing(root, [*names, *SCHEMA_NAMES])
        if found is not None:
            conv.schema_sql, conv.schema_source = _read_text(found[0]), found[1]
    conv.accounts = _accounts(app_spec, conv.manifest)
    if app_spec is not None:
        conv.api_service = app_spec.api_service or _service_by_role(app_spec, ServiceRole.BACKEND) or "api"
        conv.db_service = app_spec.database_service or _service_by_role(app_spec, ServiceRole.TARGET_DATABASE) or "db"
    conv.commands, conv.command_descriptions = _commands(conv.manifest, app_spec, conv.warnings)
    return conv


def _manifest_path(manifest: dict[str, Any], key: str) -> str | None:
    for candidate in (key, f"{key}_path"):
        value = manifest.get(candidate)
        if isinstance(value, str) and value:
            return value
    return None


def _service_by_role(app_spec: AppSpec, role: ServiceRole) -> str | None:
    names = [s.name for s in app_spec.services if s.role == role]
    return names[0] if len(names) == 1 else None


def _accounts(app_spec: AppSpec | None, manifest: dict[str, Any]) -> list[str]:
    accounts: list[str] = list(app_spec.synthetic_accounts) if app_spec else []
    raw = manifest.get("synthetic_accounts")
    if isinstance(raw, list):
        for item in raw:
            name = (
                item
                if isinstance(item, str)
                else (item.get("id") or item.get("name"))
                if isinstance(item, dict)
                else None
            )
            if isinstance(name, str) and name and name not in accounts:
                accounts.append(name)
    return accounts


def _commands(
    manifest: dict[str, Any], app_spec: AppSpec | None, warnings: list[str]
) -> tuple[list[ApprovedCommand], dict[str, str]]:
    raw = manifest.get("oracle_commands")
    if not isinstance(raw, list):
        return [], {}
    services = {s.name for s in app_spec.services} if app_spec else None
    out: list[ApprovedCommand] = []
    descriptions: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        description = str(item.get("description") or "")[:300]
        data = {k: v for k, v in item.items() if k in ApprovedCommand.model_fields}
        try:
            command = ApprovedCommand.model_validate(data)
        except ValidationError:
            warnings.append("an oracle_commands entry in bugclone.app.yaml is invalid and was ignored")
            continue
        if services is not None and command.service not in services:
            warnings.append(f"oracle command {command.command_id!r} names unknown service {command.service!r}; ignored")
            continue
        out.append(command)
        descriptions[command.command_id] = description
    return out, descriptions
