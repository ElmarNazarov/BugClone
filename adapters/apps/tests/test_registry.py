# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest

from bugclone_adapter_sdk import ENTRY_POINT_GROUP, AdapterLifecycleError, AdapterRegistry
from bugclone_adapters_apps import get_app_adapter, list_app_adapters
from bugclone_domain.protocols import AppAdapter

BUILTIN = ["compose-generic", "django", "fastapi-postgres", "generic-http", "nestjs", "node-express-postgres"]


@pytest.mark.req("FP-01", "FP-02")
def test_list_app_adapters() -> None:
    manifests = list_app_adapters()
    assert [m.name for m in manifests] == BUILTIN
    for m in manifests:
        assert m.kind == "app" and m.protocol_version == "bugclone.adapter.v1"
        assert m.trusted and m.license_spdx == "Apache-2.0"
        assert "read_only_inspection" in m.supported_features
        assert "code_execution_during_inspection" in m.unsupported_features


@pytest.mark.req("FP-01")
@pytest.mark.parametrize("name", BUILTIN)
def test_get_app_adapter_returns_protocol_instances(name: str) -> None:
    adapter = get_app_adapter(name)
    assert isinstance(adapter, AppAdapter)
    assert adapter.manifest.name == name
    assert get_app_adapter(name) is not adapter


@pytest.mark.req("FP-01", "FT-01")
def test_unknown_adapter_is_unsupported() -> None:
    with pytest.raises(AdapterLifecycleError) as exc:
        get_app_adapter("rails")
    assert exc.value.lifecycle_code == "unsupported"
    assert "fastapi-postgres" in (exc.value.remediation or "")


@pytest.mark.req("FP-24", "FT-18")
def test_registry_discovers_builtins_through_entry_points() -> None:
    registry = AdapterRegistry()
    entries = {e.name: e for e in registry.discover() if e.distribution == "bugclone-adapters-apps"}
    assert sorted(entries) == BUILTIN
    for entry in entries.values():
        assert entry.active, entry.problems
        assert entry.trust is not None and entry.trust.verdict == "trusted_builtin"
    assert [m.name for m in registry.manifests(kind="app") if m.name in BUILTIN] == BUILTIN
    adapter = registry.get("fastapi-postgres", kind="app")
    assert isinstance(adapter, AppAdapter)
    assert ENTRY_POINT_GROUP == "bugclone.adapters"
