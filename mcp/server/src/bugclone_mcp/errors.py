# SPDX-License-Identifier: Apache-2.0
"""Typed tool errors mapped from the API error envelope (§10.1) and from local validation.

A tool failure is returned as an MCP tool result with ``isError: true`` and a structured
``{"error": {...}}`` body that mirrors the REST error envelope (code, message, request id, HTTP status,
sanitized details) plus ``retryable`` and an actionable ``remediation``. Messages come from the
server envelope (sanitized server-side) or from fixed local text; input values, tokens and raw
payloads are never echoed.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import ValidationError

from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import HTTP_STATUS_BY_CODE, BugCloneError
from bugclone_sdk.errors import (
    ApprovalInvalid,
    ApprovalRequired,
    BugCloneAPIError,
    ConnectionFailed,
    InvalidResponse,
    RateLimited,
    ServerUnavailable,
    Unauthenticated,
)

#: Detail keys copied from API envelopes. Anything else is dropped (defence in depth).
_DETAIL_KEYS = frozenset(
    {
        "approval_id",
        "approval_type",
        "status",
        "capsule_id",
        "run_id",
        "case_id",
        "campaign_id",
        "finding_id",
        "plan_id",
        "policy",
        "feature",
        "errors",
        "expected",
        "actual",
        "retry_after",
        "scope",
        "required_scope",
        "review_url",
        "reason",
        "limit",
    }
)
_SECRETISH = re.compile(
    r"(?i)(bct_[A-Za-z0-9_\-]{8,}|bearer\s+\S+|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*)"
)
_MAX_MESSAGE = 500

RETRYABLE_CODES = frozenset({ErrorCode.BACKEND_UNAVAILABLE, ErrorCode.QUOTA_EXCEEDED, ErrorCode.CONFLICT})


def scrub(text: str, limit: int = _MAX_MESSAGE) -> str:
    """Redact anything that looks like a credential and bound the length."""
    cleaned = _SECRETISH.sub("[redacted]", text)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _clean_details(details: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (details or {}).items():
        if key not in _DETAIL_KEYS:
            continue
        if isinstance(value, str):
            out[key] = scrub(value, 300)
        elif isinstance(value, (int, float, bool)) or value is None:
            out[key] = value
        elif key == "errors" and isinstance(value, list):
            out[key] = [
                {
                    "loc": [str(p)[:80] for p in (item.get("loc") or [])][:8],
                    "msg": scrub(str(item.get("msg", "")), 200),
                }
                for item in value[:20]
                if isinstance(item, dict)
            ]
        elif isinstance(value, list):
            out[key] = [scrub(str(v), 120) for v in value[:20]]
    return out


class ToolError(Exception):
    """A typed, user-presentable tool failure."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        http_status: int | None = None,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
        remediation: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = scrub(message)
        self.http_status = http_status if http_status is not None else HTTP_STATUS_BY_CODE.get(code, 500)
        self.request_id = request_id
        self.details = _clean_details(details)
        self.remediation = remediation
        self.retryable = retryable if retryable is not None else code in RETRYABLE_CODES

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "code": self.code.value,
            "message": self.message,
            "http_status": self.http_status,
            "retryable": self.retryable,
            "details": self.details,
        }
        if self.request_id:
            body["request_id"] = self.request_id
        if self.remediation:
            body["remediation"] = self.remediation
        return {"error": body}

    def text(self) -> str:
        parts = [f"{self.code.value}: {self.message}"]
        if self.remediation:
            parts.append(f"Remediation: {self.remediation}")
        if self.request_id:
            parts.append(f"(request {self.request_id})")
        return " ".join(parts)


_REMEDIATION: dict[ErrorCode, str] = {
    ErrorCode.UNAUTHENTICATED: (
        "the BugClone token is missing, expired or revoked: set BUGCLONE_TOKEN (or run `bugclone init`) for stdio, "
        "or send a valid `Authorization: Bearer` token to the HTTP endpoint"
    ),
    ErrorCode.FORBIDDEN: "the token lacks the required scope or project role; ask a project owner for access",
    ErrorCode.POLICY_DENIED: "the project policy forbids this action; a project owner must change the policy",
    ErrorCode.APPROVAL_REQUIRED: (
        "a human must review and decide the approval in the BugClone UI or with `bugclone approval review`; "
        "MCP clients can never approve"
    ),
    ErrorCode.APPROVAL_EXPIRED: "the approval expired or no longer matches the spec; request a new human review",
    ErrorCode.APPROVAL_SCOPE_MISMATCH: "the spec changed after approval; request a new human review",
    ErrorCode.NOT_FOUND: "check the identifier; resources of other projects are reported as not found",
    ErrorCode.BACKEND_UNAVAILABLE: "start the BugClone API (`bugclone up`) and check BUGCLONE_API_URL",
    ErrorCode.QUOTA_EXCEEDED: "rate limit reached; retry later",
    ErrorCode.BUDGET_EXHAUSTED: "the case budget is exhausted; a developer must raise the budget",
    ErrorCode.IDEMPOTENCY_CONFLICT: "the idempotency key was used for a different request; use a new key",
    ErrorCode.VERSION_CONFLICT: "the resource changed; reload it and retry",
    ErrorCode.SCHEMA_MISMATCH: "the API answered with an unexpected shape; check that API and MCP versions match",
}


def remediation_for(code: ErrorCode) -> str | None:
    return _REMEDIATION.get(code)


def from_api_error(exc: BugCloneAPIError) -> ToolError:
    """Map a typed SDK error (built from the REST envelope) to a tool error."""
    code = exc.code if isinstance(exc.code, ErrorCode) else ErrorCode.INTERNAL
    details = dict(exc.details or {})
    if isinstance(exc, ApprovalRequired) and exc.approval_id:
        details["approval_id"] = exc.approval_id
    if exc.retry_after is not None:
        details["retry_after"] = exc.retry_after
    if isinstance(exc, ConnectionFailed):
        message = "the BugClone API is unreachable"
        code = ErrorCode.BACKEND_UNAVAILABLE
    elif isinstance(exc, InvalidResponse):
        message = exc.message
        code = ErrorCode.SCHEMA_MISMATCH
    else:
        message = exc.message
    status = exc.status_code if exc.status_code else HTTP_STATUS_BY_CODE.get(code, 500)
    retryable: bool | None = None
    if isinstance(exc, (ServerUnavailable, RateLimited)):
        retryable = True
    elif isinstance(exc, (Unauthenticated, ApprovalRequired, ApprovalInvalid)):
        retryable = False
    return ToolError(
        code,
        message,
        http_status=status,
        request_id=exc.request_id,
        details=details,
        remediation=remediation_for(code),
        retryable=retryable,
    )


def from_validation_error(exc: ValidationError, *, what: str = "arguments") -> ToolError:
    """Pydantic validation failure -> VALIDATION_FAILED with locations and messages only (no input values)."""
    errors = [
        {"loc": [str(p) for p in item.get("loc", ())], "msg": str(item.get("msg", "invalid"))}
        for item in exc.errors(include_input=False, include_url=False)[:20]
    ]
    return ToolError(ErrorCode.VALIDATION_FAILED, f"invalid {what}", details={"errors": errors})


def from_exception(exc: BaseException) -> ToolError:
    """Last-resort mapping. Unexpected exceptions never leak their text (it may contain payload data)."""
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, BugCloneAPIError):
        return from_api_error(exc)
    if isinstance(exc, ValidationError):
        return from_validation_error(exc)
    if isinstance(exc, BugCloneError):
        return ToolError(exc.code, exc.message, details=exc.details, remediation=remediation_for(exc.code))
    if isinstance(exc, TimeoutError):
        return ToolError(
            ErrorCode.BACKEND_UNAVAILABLE,
            "the BugClone API did not answer in time",
            remediation=remediation_for(ErrorCode.BACKEND_UNAVAILABLE),
            retryable=True,
        )
    return ToolError(ErrorCode.INTERNAL, f"internal error in the MCP server ({type(exc).__name__})")


def unsupported(feature: str, detail: str, remediation: str) -> ToolError:
    """Honest 'not available on this deployment' result (never a simulated success)."""
    return ToolError(
        ErrorCode.BACKEND_UNAVAILABLE,
        detail,
        http_status=503,
        details={"feature": feature, "status": "unsupported"},
        remediation=remediation,
        retryable=False,
    )
