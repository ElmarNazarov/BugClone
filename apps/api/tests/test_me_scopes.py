# SPDX-License-Identifier: Apache-2.0
"""``GET /me`` never fails for token scopes this server does not know (contracts 0.11 §6; FR-01, FP-25)."""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from bugclone_api.db.models import ServiceToken
from bugclone_domain.enums import Scope
from bugclone_domain.models.api import MeOut


@pytest.mark.req("FR-01", "FP-25")
@pytest.mark.security
async def test_me_reports_unknown_stored_scopes_without_granting_them(env) -> None:
    user = await env.user("future-token", scopes=frozenset({Scope.CASE_READ}))
    async with env.tx() as session:
        token = (await session.execute(select(ServiceToken).where(ServiceToken.name == "future-token"))).scalar_one()
        await session.execute(
            update(ServiceToken)
            .where(ServiceToken.id == token.id)
            .values(scopes=["case:read", "future:telepathy", "future:telepathy", "case:read:v9"])
        )
    response = await env.client.get("/api/v1/me", headers=user.headers)
    assert response.status_code == 200, response.text
    me = MeOut.model_validate(response.json())
    assert me.token_scopes == [Scope.CASE_READ]
    assert me.unknown_scopes == ["case:read:v9", "future:telepathy"]
    # Unknown scopes grant nothing: a write still needs case:write.
    project = await env.create_project()
    denied = await env.client.post(f"/api/v1/projects/{project['id']}/cases", json={"title": "x"}, headers=user.headers)
    assert denied.status_code in (403, 404)


@pytest.mark.req("FR-01")
async def test_me_has_no_unknown_scopes_for_ordinary_tokens(env) -> None:
    me = MeOut.model_validate((await env.client.get("/api/v1/me", headers=env.owner.headers)).json())
    assert me.unknown_scopes == [] and me.token_scopes
