# SPDX-License-Identifier: Apache-2.0
"""Contracts 0.13 (FP-06): AppSpec.composite, LaunchManifest.held_services and Redis key templates."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from bugclone_domain.canonical import content_hash
from bugclone_domain.models.app import AppSpec, CompositeDatasetSpec, LaunchManifest
from bugclone_domain.models.platform import redis_key_glob, redis_key_id

SERVICES: list[dict[str, Any]] = [
    {"name": "api", "role": "backend", "image": "example.test/api:1.0", "internal_port": 8000, "depends_on": ["pg"]},
    {"name": "pg", "role": "target_database", "image": "postgres:16-alpine"},
    {"name": "cache", "role": "cache", "image": "redis:7.4-alpine"},
]
COMPOSITE: dict[str, Any] = {
    "stores": [{"service": "pg", "schema_ref": "db/schema.sql"}, {"service": "cache"}],
    "logical_entity_map_ref": "bugclone/entity-map.json",
    "fixture_set_ref": "bugclone/fixture-set.json",
}


def _app(**extra: Any) -> AppSpec:
    return AppSpec.model_validate({"source": {}, "adapter": "generic", "services": SERVICES, **extra})


def _manifest(**extra: Any) -> LaunchManifest:
    return LaunchManifest.model_validate(
        {
            "manifest_id": "lm-1",
            "project_id": "p1",
            "run_id": "r1",
            "app_spec_hash": "sha256:" + "0" * 64,
            "services": SERVICES,
            "runtime": {},
            **extra,
        }
    )


@pytest.mark.req("FP-06", "FT-04")
def test_app_spec_declares_a_composite_dataset_and_keeps_old_hashes() -> None:
    plain = _app()
    assert "composite" not in plain.model_dump(mode="json")
    assert content_hash(plain) == content_hash(AppSpec.model_validate(plain.model_dump(mode="json")))
    app = _app(composite=COMPOSITE)
    assert app.composite is not None
    assert app.composite.store_services() == ["pg", "cache"]
    wire = app.model_dump(mode="json")["composite"]
    assert wire["stores"][1] == {"service": "cache"}
    assert AppSpec.model_validate(app.model_dump(mode="json")) == app


@pytest.mark.req("FP-06", "FT-04")
@pytest.mark.parametrize(
    "change",
    [
        {"stores": [{"service": "pg"}]},
        {"stores": [{"service": "pg"}, {"service": "pg"}]},
        {"logical_entity_map_ref": "/etc/map.json"},
        {"fixture_set_ref": "../outside.json"},
        {"fixture_set_ref": "C:/fixtures.json"},
        {"stores": [{"service": "pg", "schema_ref": "a\\b.sql"}, {"service": "cache"}]},
    ],
)
def test_composite_dataset_rejects_bad_declarations(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CompositeDatasetSpec.model_validate({**COMPOSITE, **change})


@pytest.mark.req("FP-06", "FT-04")
def test_composite_stores_must_be_services_of_the_app() -> None:
    with pytest.raises(ValidationError, match="does not declare"):
        _app(composite={**COMPOSITE, "stores": [{"service": "pg"}, {"service": "mongo"}]})


@pytest.mark.req("FP-06", "FT-04")
def test_launch_manifest_holds_services_back_without_changing_old_documents() -> None:
    plain = _manifest()
    assert "held_services" not in plain.model_dump(mode="json")
    held = _manifest(held_services=["api"])
    assert held.held_services == ["api"]
    with pytest.raises(ValidationError, match="distinct services"):
        _manifest(held_services=["api", "api"])
    with pytest.raises(ValidationError, match="distinct services"):
        _manifest(held_services=["worker"])
    with pytest.raises(ValidationError, match="depend on held services"):
        _manifest(held_services=["pg"])  # api starts at provision time but needs the held pg


@pytest.mark.req("FP-06", "FT-04")
def test_redis_key_templates_map_keys_to_ids() -> None:
    assert redis_key_glob("shop:cart:{id}") == "shop:cart:*"
    assert redis_key_glob("a*b?[c]:{id}:x") == "a\\*b\\?\\[c\\]:*:x"
    assert redis_key_id("shop:cart:{id}", "shop:cart:c1") == "c1"
    assert redis_key_id("shop:{id}:cart", "shop:7:cart") == "7"
    assert redis_key_id("shop:cart:{id}", "shop:cart:") is None
    assert redis_key_id("shop:cart:{id}", "shop:session:c1") is None
    with pytest.raises(ValueError):
        redis_key_glob("shop:cart")
