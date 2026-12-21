# SPDX-License-Identifier: Apache-2.0
"""Liveness and readiness (mounted under ``/api/v1`` and at the root)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from bugclone_api.auth import app_state, authenticate
from bugclone_domain.enums import Scope
from bugclone_domain.errors import BugCloneError
from bugclone_domain.models.api import HealthOut, ReadyOut
from bugclone_domain.version import TOOL_VERSION

router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=HealthOut)
async def healthz() -> HealthOut:
    return HealthOut(build_version=TOOL_VERSION)


@router.get("/readyz", response_model=ReadyOut, responses={503: {"model": ReadyOut}})
async def readyz(request: Request) -> JSONResponse:
    """Ready = metadata DB reachable and schema at head. Dependency details only for operators."""
    state = app_state(request)
    deps: dict[str, bool] = {"database": False, "migrations": False}
    try:
        await state.ensure_ready()
        async with state.db.session() as session:
            await session.execute(text("SELECT 1"))
        deps["database"] = True
        deps["migrations"] = state.migrations_ok
    except BugCloneError:
        pass
    except Exception:  # readiness must never raise
        deps["database"] = False
    deps["artifact_store"] = state.ports.store is not None
    deps["upload_validator"] = state.ports.validate_upload is not None
    deps["privacy_scanner"] = state.ports.scan_content is not None
    deps["signing_key"] = state.signing_key is not None
    ready = deps["database"] and deps["migrations"] and deps["signing_key"]
    show_details = False
    if request.headers.get("authorization"):
        try:
            principal = await authenticate(request, state)
            show_details = principal.has_global_scope(Scope.WORKERS_ADMIN)
        except Exception:
            show_details = False
    body = ReadyOut(ready=ready, dependencies=deps if show_details else {})
    return JSONResponse(status_code=200 if ready else 503, content=body.model_dump(mode="json"))
