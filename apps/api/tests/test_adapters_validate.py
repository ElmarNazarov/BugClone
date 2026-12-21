# SPDX-License-Identifier: Apache-2.0
"""``POST /adapters/validate`` (FP-24, TH-07): manifest compatibility, host requirements, plugin trust on
distribution metadata (no plugin import) and the INSTALL_ADAPTER approval for unpinned third-party adapters."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from bugclone_api.db.models import AdapterInstallation
from bugclone_domain.enums import Role

THIRD_PARTY = "acme-bugclone-adapter"


def _manifest(name: str = "acme-widget", **extra: Any) -> dict[str, Any]:
    return {"manifest": {"kind": "app", "name": name, "version": "1.2.0", **extra}}


def _entry_points(*pairs: tuple[str, str | None]) -> Any:
    """Fake ``bugclone.adapters`` entry points: (adapter name, distribution name or None)."""

    def source() -> list[Any]:
        return [
            SimpleNamespace(
                name=name,
                value="never.imported:factory",
                dist=None if dist is None else SimpleNamespace(metadata={"Name": dist}, version="1.2.0"),
            )
            for name, dist in pairs
        ]

    return source


@pytest.fixture
def plugins(env) -> None:
    env.state.adapter_entry_points = _entry_points(
        ("fastapi-postgres", "bugclone-adapters-apps"),
        ("acme-widget-pro", THIRD_PARTY),
        ("shady", "shady-plugins"),
        ("orphan", None),
    )
    policy_dir = env.settings.home / "adapters"
    policy_dir.mkdir(parents=True, exist_ok=True)
    (policy_dir / "trust-policy.json").write_text(json.dumps({"allowlist": [THIRD_PARTY]}), encoding="utf-8")


@pytest.mark.req("FP-24")
async def test_manifest_compatibility_and_host_checks(env, plugins, code) -> None:
    project = await env.create_project()
    url = f"/api/v1/adapters/validate?project_id={project['id']}"
    fresh = await env.client.post(url, json=_manifest(trusted=True), headers=env.owner.headers)
    assert fresh.status_code == 200, fresh.text
    body = fresh.json()
    assert body["installed"] is False and body["level"] == "supported"
    assert body["manifest"]["trusted"] is False, "a client cannot declare its own manifest trusted"
    incompatible = await env.client.post(
        url, json=_manifest(compatibility={"bugclone": ">=99"}), headers=env.owner.headers
    )
    assert incompatible.json()["level"] == "blocked"
    assert any(p.startswith("incompatible_version") for p in incompatible.json()["problems"])
    missing_host = await env.client.post(
        url, json=_manifest(required_host=["quantum-annealer"]), headers=env.owner.headers
    )
    assert missing_host.json()["level"] == "blocked"
    assert missing_host.json()["reports"][0]["remediation"]
    invalid = await env.client.post(url, json=_manifest(name="Bad Name!"), headers=env.owner.headers)
    assert invalid.status_code == 422 and code(invalid) == "VALIDATION_FAILED"
    wrong_protocol = await env.client.post(
        url, json=_manifest(protocol_version="bugclone.adapter.v0"), headers=env.owner.headers
    )
    assert wrong_protocol.status_code == 422


@pytest.mark.req("FP-24", "TH-07")
@pytest.mark.security
async def test_plugin_trust_and_install_approval(env, plugins, code) -> None:
    project = await env.create_project()
    url = f"/api/v1/adapters/validate?project_id={project['id']}"
    builtin = (await env.client.post(url, json=_manifest("fastapi-postgres"), headers=env.owner.headers)).json()
    assert builtin["installed"] is True and builtin["trust_verdict"] == "trusted_builtin"
    assert builtin["level"] == "supported" and builtin["manifest"]["trusted"] is True
    shady = (await env.client.post(url, json=_manifest("shady"), headers=env.owner.headers)).json()
    assert shady["level"] == "blocked" and shady["trust_verdict"] == "rejected"
    orphan = (await env.client.post(url, json=_manifest("orphan"), headers=env.owner.headers)).json()
    assert orphan["level"] == "blocked"

    requested = await env.client.post(url, json=_manifest("acme-widget-pro"), headers=env.owner.headers)
    assert requested.status_code == 202, requested.text
    pending = requested.json()
    assert pending["trust_verdict"] == "approval_required" and pending["level"] == "blocked"
    approval = (await env.client.get(f"/api/v1/approvals/{pending['approval_id']}", headers=env.owner.headers)).json()
    assert approval["approval_type"] == "INSTALL_ADAPTER"
    assert approval["scope"]["destinations"] == [f"adapter:{THIRD_PARTY}==1.2.0"]
    same = (await env.client.post(url, json=_manifest("acme-widget-pro"), headers=env.owner.headers)).json()
    assert same["approval_id"] == pending["approval_id"], "an identical pending request is reused"

    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text
    async with env.session() as session:
        row = (await session.execute(select(AdapterInstallation))).scalar_one()
        assert row.name == THIRD_PARTY and row.status == "APPROVED" and row.trusted is False
        assert row.manifest["approved_projects"] == [project["id"]]
    approved = await env.client.post(url, json=_manifest("acme-widget-pro"), headers=env.owner.headers)
    assert approved.status_code == 200
    assert approved.json()["trust_verdict"] == "approved_unpinned" and approved.json()["level"] == "experimental"
    assert approved.json()["manifest"]["trusted"] is False

    other = await env.create_project("Other")
    elsewhere = await env.client.post(
        f"/api/v1/adapters/validate?project_id={other['id']}",
        json=_manifest("acme-widget-pro"),
        headers=env.owner.headers,
    )
    assert elsewhere.status_code == 202, "an approval is scoped to the project that granted it"


@pytest.mark.req("FP-24", "NFR-15")
@pytest.mark.security
async def test_validate_requires_project_owner_or_operator(env, plugins, code) -> None:
    project = await env.create_project()
    plain_owner = await env.user("plain-owner")
    own_project = await env.create_project("Own", user=plain_owner)
    no_project = await env.client.post("/api/v1/adapters/validate", json=_manifest(), headers=plain_owner.headers)
    assert no_project.status_code == 403 and code(no_project) == "FORBIDDEN"
    with_project = await env.client.post(
        f"/api/v1/adapters/validate?project_id={own_project['id']}", json=_manifest(), headers=plain_owner.headers
    )
    assert with_project.status_code == 200
    operator = await env.user("operator", system_roles=["operator"])
    as_operator = await env.client.post("/api/v1/adapters/validate", json=_manifest(), headers=operator.headers)
    assert as_operator.status_code == 200
    unpinned = (
        await env.client.post("/api/v1/adapters/validate", json=_manifest("acme-widget-pro"), headers=operator.headers)
    ).json()
    assert unpinned["approval_id"] is None and any(p.startswith("approval_required") for p in unpinned["problems"])
    developer = await env.user("dev")
    await env.add_member(project["id"], developer.id, Role.DEVELOPER)
    denied = await env.client.post(
        f"/api/v1/adapters/validate?project_id={project['id']}", json=_manifest(), headers=developer.headers
    )
    assert denied.status_code == 403
    outsider = await env.user("outsider")
    hidden = await env.client.post(
        f"/api/v1/adapters/validate?project_id={project['id']}", json=_manifest(), headers=outsider.headers
    )
    assert hidden.status_code == 404


@pytest.mark.req("FP-24")
async def test_invalid_trust_policy_is_reported_not_ignored(env, plugins, code) -> None:
    project = await env.create_project()
    (env.settings.home / "adapters" / "trust-policy.json").write_text('{"allowlist": 5}', encoding="utf-8")
    response = await env.client.post(
        f"/api/v1/adapters/validate?project_id={project['id']}", json=_manifest(), headers=env.owner.headers
    )
    assert response.status_code == 503 and code(response) == "BACKEND_UNAVAILABLE"
    assert response.json()["error"]["details"]["remediation"]
