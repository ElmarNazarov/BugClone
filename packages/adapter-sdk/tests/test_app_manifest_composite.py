# SPDX-License-Identifier: Apache-2.0
"""bugclone.app.yaml declares a composite multi-store dataset (FP-06): copied into AppSpec.composite."""

from __future__ import annotations

import pytest

from bugclone_adapter_sdk.app_manifest import app_spec_from_manifest, parse_app_manifest
from bugclone_adapter_sdk.errors import AdapterLifecycleError
from bugclone_domain.models.app import AppSourceLock

MANIFEST = """
schema_version: bugclone.app-manifest.v1
name: shop
adapter: generic
services:
  - name: db
    role: target_database
    image: postgres:16-alpine
  - name: cache
    role: cache
    image: redis:7.4-alpine
  - name: api
    role: backend
    image: example.test/shop-api:1.0
    internal_port: 8000
    depends_on: [db, cache]
composite:
  stores:
    - service: db
      schema_ref: db/schema.sql
    - service: cache
  logical_entity_map_ref: bugclone/entity-map.json
  fixture_set_ref: bugclone/fixture-set.json
"""


@pytest.mark.req("FP-06", "FT-04")
def test_manifest_composite_block_reaches_the_app_spec() -> None:
    manifest = parse_app_manifest(MANIFEST)
    assert "bugclone/entity-map.json" in manifest.referenced_paths()
    assert "db/schema.sql" in manifest.referenced_paths()
    app = app_spec_from_manifest(manifest, source=AppSourceLock())
    assert app.composite is not None
    assert app.composite.store_services() == ["db", "cache"]
    assert app.composite.fixture_set_ref == "bugclone/fixture-set.json"


@pytest.mark.req("FP-06", "FT-04")
def test_manifest_composite_block_must_name_declared_services() -> None:
    with pytest.raises(AdapterLifecycleError):
        parse_app_manifest(MANIFEST.replace("- service: cache", "- service: queue"))
