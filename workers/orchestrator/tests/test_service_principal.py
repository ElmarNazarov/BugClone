# SPDX-License-Identifier: Apache-2.0
"""The worker's service principal is created once, also when runs start at the same moment (TH-11)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import func, select

from bugclone_api.db.models import Principal
from bugclone_orchestrator import principal as principal_mod


@pytest.mark.req("TH-11", "NFR-15")
async def test_a_principal_created_meanwhile_by_another_run_is_reused(
    stack_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with stack_factory() as stack:
        async with stack.ctx.database.transaction() as session:
            first = await principal_mod.ensure_service_principal(session)
        real_lookup = principal_mod._lookup
        calls: list[int] = []

        async def stale_first_lookup(session: Any) -> str | None:
            calls.append(1)
            return None if len(calls) == 1 else await real_lookup(session)

        monkeypatch.setattr(principal_mod, "_lookup", stale_first_lookup)
        async with stack.ctx.database.transaction() as session:
            again = await principal_mod.ensure_service_principal(session)
        assert again == first
        async with stack.ctx.database.session() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(Principal)
                    .where(Principal.subject == principal_mod.SERVICE_SUBJECT)
                )
            ).scalar_one()
        assert count == 1
