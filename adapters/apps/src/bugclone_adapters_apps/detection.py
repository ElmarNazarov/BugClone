# SPDX-License-Identifier: Apache-2.0
"""Adapter detection: ``bugclone.app.yaml`` first, then read-only layout heuristics."""

from __future__ import annotations

from pathlib import Path

from bugclone_adapter_sdk import APP_MANIFEST_FILENAMES, AdapterLifecycleError, find_app_manifest, load_app_manifest
from bugclone_adapters_apps.compose import find_compose
from bugclone_adapters_apps.snapshot import SnapshotReader, is_link
from bugclone_adapters_apps.sources import node_dependencies, python_dependencies
from bugclone_domain.protocols import SourceRefInput

DETECTION_ORDER = ("django", "fastapi-postgres", "nestjs", "node-express-postgres", "compose-generic", "generic-http")


def detect_reader(reader: SnapshotReader) -> str:
    if any(is_link(reader.root / name) for name in APP_MANIFEST_FILENAMES):
        raise AdapterLifecycleError("permission_denied", "symlinked bugclone.app.yaml is not accepted")
    manifest_path = find_app_manifest(reader.root)
    if manifest_path is not None:
        return load_app_manifest(manifest_path).adapter
    py = python_dependencies(reader)
    node = node_dependencies(reader)
    if reader.is_file("manage.py") or "django" in py:
        return "django"
    if "fastapi" in py:
        return "fastapi-postgres"
    if "@nestjs/core" in node:
        return "nestjs"
    if "express" in node:
        return "node-express-postgres"
    if find_compose(reader) is not None:
        return "compose-generic"
    if reader.is_file("Dockerfile"):
        return "generic-http"
    raise AdapterLifecycleError(
        "unsupported",
        "no supported application layout detected",
        remediation="add a bugclone.app.yaml describing the services, or a Dockerfile / compose.yaml",
    )


def detect_adapter(snapshot_dir: Path) -> str:
    """Name of the app adapter for a snapshot directory (the manifest's ``adapter`` wins)."""
    return detect_reader(SnapshotReader(SourceRefInput(source_id="detect", snapshot_dir=str(snapshot_dir))))
