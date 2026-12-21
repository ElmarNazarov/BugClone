# SPDX-License-Identifier: Apache-2.0
"""FastAPI application factory: ``create_app(settings=None, *, ports=None)``."""

from __future__ import annotations

import importlib
import logging
import pkgutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware import Middleware

from bugclone_api import routers as routers_pkg
from bugclone_api.auth import authenticate, get_state
from bugclone_api.context import current_request_id
from bugclone_api.db import Database
from bugclone_api.errors import QuotaExceededError
from bugclone_api.metrics import scrape_token, scrape_token_matches
from bugclone_api.middleware import (
    BodyLimitMiddleware,
    IdempotencyMiddleware,
    RequestContextMiddleware,
    route_template,
)
from bugclone_api.ports import Ports
from bugclone_api.principal import AuthPrincipal
from bugclone_api.services import audit
from bugclone_api.settings import Settings, get_settings
from bugclone_api.state import AppState
from bugclone_domain.enums import ErrorCode, Scope
from bugclone_domain.errors import BugCloneError, ErrorBody, ErrorEnvelope, ForbiddenError, UnauthenticatedError
from bugclone_domain.version import TOOL_VERSION as BUILD_VERSION

logger = logging.getLogger("bugclone_api")

API_PREFIX = "/api/v1"
_DENIAL_CODES = frozenset({ErrorCode.FORBIDDEN, ErrorCode.POLICY_DENIED, ErrorCode.APPROVAL_REQUIRED})


def discover_routers() -> list[tuple[str, APIRouter]]:
    """Every module in ``bugclone_api.routers`` that defines ``router: APIRouter`` (guide §7)."""
    found: list[tuple[str, APIRouter]] = []
    for module_info in sorted(pkgutil.iter_modules(routers_pkg.__path__), key=lambda m: m.name):
        if module_info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{routers_pkg.__name__}.{module_info.name}")
        router = getattr(module, "router", None)
        if isinstance(router, APIRouter):
            found.append((module_info.name, router))
    return found


def _envelope_response(
    status: int,
    code: ErrorCode,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorEnvelope(
        error=ErrorBody(code=code, message=message, request_id=current_request_id(), details=details or {})
    )
    return JSONResponse(status_code=status, content=body.model_dump(mode="json"), headers=headers)


def _operation(request: Request) -> str:
    return f"{request.method} {route_template(request.scope)}"[:100]


async def _audit_denial(request: Request, exc: BugCloneError) -> None:
    """Denied project-scoped requests are appended to the owning project's audit chain (NFR-15)."""
    state: AppState | None = getattr(request.app.state, "bugclone", None)
    principal: AuthPrincipal | None = getattr(request.state, "principal", None)
    project_id: str | None = getattr(exc, "audit_project_id", None)
    if state is None or principal is None:
        return
    if exc.code not in _DENIAL_CODES and project_id is None:
        return
    state.metrics.denials.labels(exc.code.value).inc()
    try:
        async with state.db.transaction() as session:
            await audit.record(
                session,
                operation=_operation(request),
                outcome="denied",
                project_id=project_id,
                principal_id=principal.id,
                subject_ref=None,
                metadata={"code": exc.code.value},
            )
    except Exception as audit_exc:  # never mask the original error
        logger.warning("could not record denial audit event: %s", type(audit_exc).__name__)


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(BugCloneError)
    async def _bugclone_error(request: Request, exc: BugCloneError) -> JSONResponse:
        headers: dict[str, str] = {}
        if isinstance(exc, UnauthenticatedError):
            headers["WWW-Authenticate"] = "Bearer"
        if isinstance(exc, QuotaExceededError):
            headers["Retry-After"] = str(max(1, int(exc.retry_after_seconds + 0.999)))
        if exc.http_status in (403, 404):
            await _audit_denial(request, exc)
        return _envelope_response(exc.http_status, exc.code, exc.message, exc.details, headers or None)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", ""))[:300],
                "type": err.get("type"),
            }
            for err in exc.errors()[:50]
        ]
        return _envelope_response(422, ErrorCode.VALIDATION_FAILED, "request validation failed", {"errors": errors})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        mapping = {
            401: ErrorCode.UNAUTHENTICATED,
            403: ErrorCode.FORBIDDEN,
            404: ErrorCode.NOT_FOUND,
            409: ErrorCode.CONFLICT,
            413: ErrorCode.PAYLOAD_TOO_LARGE,
            415: ErrorCode.UNSUPPORTED_MEDIA,
            422: ErrorCode.VALIDATION_FAILED,
            429: ErrorCode.QUOTA_EXCEEDED,
            503: ErrorCode.BACKEND_UNAVAILABLE,
        }
        code = mapping.get(exc.status_code, ErrorCode.INVALID_REQUEST if exc.status_code < 500 else ErrorCode.INTERNAL)
        message = "not found" if exc.status_code == 404 else str(exc.detail)[:300]
        return _envelope_response(exc.status_code, code, message, headers=dict(exc.headers or {}) or None)

    @app.exception_handler(StaleDataError)
    async def _stale(_request: Request, _exc: StaleDataError) -> JSONResponse:
        return _envelope_response(
            409, ErrorCode.VERSION_CONFLICT, "resource was modified concurrently; reload and retry"
        )

    @app.exception_handler(SAIntegrityError)
    async def _integrity(_request: Request, _exc: SAIntegrityError) -> JSONResponse:
        return _envelope_response(409, ErrorCode.CONFLICT, "conflicting concurrent change; retry the request")


def create_app(settings: Settings | None = None, *, ports: Ports | None = None) -> FastAPI:
    """Build the control-plane app. ``ports`` overrides sibling-package discovery (tests inject fakes).

    Construction is side-effect free: the database engine connects lazily and the default ports
    (artifact store directories, validators, scanners) are built in the lifespan / on first request.
    """
    settings = settings or get_settings()
    state = AppState(settings=settings, db=Database(settings.resolved_database_url()), injected_ports=ports)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await state.ensure_ready()
        try:
            yield
        finally:
            await state.close()

    middleware = [
        Middleware(RequestContextMiddleware),
        Middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "If-Match",
                "Last-Event-ID",
                "X-Request-ID",
            ],
            expose_headers=["X-Request-ID", "ETag", "Retry-After", "Idempotent-Replayed", "Location"],
            max_age=600,
        ),
        Middleware(BodyLimitMiddleware, max_bytes=settings.max_json_body_bytes),
        Middleware(IdempotencyMiddleware, max_body_bytes=settings.max_json_body_bytes),
    ]
    app = FastAPI(
        title="BugClone API",
        version=BUILD_VERSION,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
        middleware=middleware,
    )
    app.state.bugclone = state
    install_exception_handlers(app)

    for name, router in discover_routers():
        app.include_router(router, prefix=API_PREFIX)
        if name == "health":
            app.include_router(router, include_in_schema=False)

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request) -> Response:
        app_state = await get_state(request)
        settings_ = app_state.settings
        if settings_.metrics_require_auth:
            token = await scrape_token(
                settings_.metrics_token.get_secret_value() if settings_.metrics_token else None,
                settings_.metrics_token_file,
            )
            # The scrape token opens /metrics and nothing else; any other bearer is a normal API credential.
            if not scrape_token_matches(request.headers.get("authorization"), token):
                principal = await authenticate(request, app_state)
                if not principal.has_global_scope(Scope.WORKERS_ADMIN):
                    raise ForbiddenError("metrics require the operator role or the metrics scrape token")
        async with app_state.db.session() as session:
            await app_state.metrics.refresh(
                session, unhealthy_after_s=app_state.settings.worker_unhealthy_after_seconds
            )
        return Response(app_state.metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

    return app
