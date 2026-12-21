# SPDX-License-Identifier: Apache-2.0
"""BugClone built-in app adapters.

Public API::

    list_app_adapters() -> list[AdapterManifest]
    get_app_adapter(name) -> AppAdapter
    detect_adapter(snapshot_dir: Path) -> str

Adapters are registered under the ``bugclone.adapters`` entry-point group, so the SDK registry
(:class:`bugclone_adapter_sdk.AdapterRegistry`) discovers them like any plugin.
"""

from __future__ import annotations

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps.adapters import (
    ADAPTER_VERSION,
    BUILTIN_ADAPTERS,
    BaseAppAdapter,
    ComposeGenericAdapter,
    DjangoAdapter,
    FastApiPostgresAdapter,
    GenericHttpAdapter,
    NestJsAdapter,
    NodeExpressPostgresAdapter,
)
from bugclone_adapters_apps.compose import COMPOSE_FILENAMES, parse_compose
from bugclone_adapters_apps.detection import DETECTION_ORDER, detect_adapter
from bugclone_adapters_apps.seed import build_seed_plan
from bugclone_adapters_apps.snapshot import SnapshotReader
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.protocols import AppAdapter

_BY_NAME: dict[str, type[BaseAppAdapter]] = {cls.adapter_name: cls for cls in BUILTIN_ADAPTERS}


def list_app_adapters() -> list[AdapterManifest]:
    """Manifests of all built-in app adapters, sorted by name."""
    return [cls().manifest for cls in sorted(BUILTIN_ADAPTERS, key=lambda c: c.adapter_name)]


def get_app_adapter(name: str) -> AppAdapter:
    """A fresh instance of the built-in app adapter ``name`` (``unsupported`` if unknown)."""
    cls = _BY_NAME.get(name)
    if cls is None:
        raise AdapterLifecycleError(
            "unsupported",
            f"no built-in app adapter named {name!r}",
            remediation="choose one of: " + ", ".join(sorted(_BY_NAME)),
        )
    return cls()


__all__ = [
    "ADAPTER_VERSION",
    "BUILTIN_ADAPTERS",
    "COMPOSE_FILENAMES",
    "DETECTION_ORDER",
    "BaseAppAdapter",
    "ComposeGenericAdapter",
    "DjangoAdapter",
    "FastApiPostgresAdapter",
    "GenericHttpAdapter",
    "NestJsAdapter",
    "NodeExpressPostgresAdapter",
    "SnapshotReader",
    "build_seed_plan",
    "detect_adapter",
    "get_app_adapter",
    "list_app_adapters",
    "parse_compose",
]
