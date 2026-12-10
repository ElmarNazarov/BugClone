"""Async BugClone REST client (Master spec §10.3; REST table in implementation guide §7).

Every endpoint of the REST v1 table has a typed method. Responses are parsed into
``bugclone_domain.models.api`` DTOs; errors become typed exceptions (``bugclone_sdk.errors``).
Mutations carry an ``Idempotency-Key`` (generated when not supplied and reused across retries);
idempotent calls are retried with exponential backoff; non-idempotent calls are never retried
silently. Long-running work returns job handles (``RunOut``, ``CapsuleOut``, ``CampaignOut``);
``stream_events`` follows a run over SSE and resumes with ``Last-Event-ID``.
"""

from __future__ import annotations

import json
import mimetypes
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Self, TypeVar
from urllib.parse import quote

import anyio
import httpx
from anyio import sleep as _sleep
from pydantic import BaseModel, TypeAdapter, ValidationError

from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ArtifactRole,
    ArtifactStatus,
    CampaignStatus,
    CapsuleVariant,
    CapsuleVerificationState,
    CaseCategory,
    CaseState,
    DataClassification,
    DataMode,
    ErrorCode,
    ExportGate,
    FindingStatus,
    InvariantReviewStatus,
    RunEventType,
    RunKind,
    RunProfile,
    RunStatus,
)
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.api import (
    AdapterOut,
    AdapterValidateRequest,
    AnalysisOut,
    ApprovalOut,
    ArtifactOut,
    AuditEventOut,
    AuditExportCreate,
    AuditExportOut,
    CampaignCreate,
    CampaignOut,
    CapabilitiesOut,
    CapsuleCreate,
    CapsuleOut,
    CaseArtifactOut,
    CaseAttach,
    CaseCreate,
    CaseOut,
    CasePatch,
    ConflictResolutionCreate,
    ConflictResolutionOut,
    CoverageOut,
    DatasetOut,
    DownloadLinkOut,
    ExperimentCreate,
    ExperimentOut,
    FindingOut,
    FindingReproduce,
    FindingReproduceOut,
    FindingReview,
    FixProposalCreate,
    GithubIssueImport,
    GithubIssuePublish,
    GroundingRequest,
    GroundingResultOut,
    HealthOut,
    IntegrationConfig,
    IntegrationOut,
    IntegrationTestOut,
    InvariantCreate,
    InvariantOut,
    ManualCorrectionCreate,
    MaskedArtifactViewOut,
    MemberOut,
    MemberSet,
    MeOut,
    OverlayOut,
    OverlayRequest,
    Page,
    PlanSubmit,
    ProjectCreate,
    ProjectOut,
    ProjectPatch,
    ReadyOut,
    ReplayRequest,
    ReportOut,
    RetentionRunCreate,
    RetentionRunOut,
    RunCreate,
    RunEventOut,
    RunOut,
    RunResume,
    RunRetry,
    ScheduleCreate,
    ScheduleOut,
    SigningKeyOut,
    SourceCreate,
    SourceOut,
    TokenCreate,
    TokenOut,
    VerifyFixRequest,
    VisualComparisonOut,
    VisualTimelineOut,
    WebhookAck,
    WorkerOut,
    WorkerPoolOut,
)
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.discovery import DiscoverySpec, InvariantSpec
from bugclone_domain.models.evidence import ConflictTrust, EvidenceConflict, Hypothesis, Observation
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.oracle import OracleResult, TestPlan
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.state import is_campaign_terminal, is_run_terminal
from bugclone_sdk._http import RetryPolicy, Transport
from bugclone_sdk.config import API_PREFIX, check_transport_security, resolve_api_url, resolve_link, resolve_token
from bugclone_sdk.errors import (
    ApprovalInvalid,
    ApprovalRequired,
    BugCloneAPIError,
    Conflict,
    ConnectionFailed,
    Gone,
    InvalidResponse,
    PolicyDenied,
    ServerError,
    ServerUnavailable,
    WaitTimeout,
)
from bugclone_sdk.models import (
    FIX_PROPOSAL_FINAL,
    AdapterValidationOut,
    CapsuleManifestOut,
    FixProposalRecord,
    IntegrationPublishRequest,
    ListPage,
    PageLike,
    PublicationOut,
    PullRequestCreate,
)
from bugclone_sdk.signing import KeySource, SignatureCheck, verify_capsule_signature
from bugclone_sdk.sse import aiter_sse

T = TypeVar("T")

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
SSE_READ_TIMEOUT = 75.0
DEFAULT_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
_CHUNK = 1024 * 1024

_ADAPTERS: dict[Any, TypeAdapter[Any]] = {}


def _adapter(tp: Any) -> TypeAdapter[Any]:
    adapter = _ADAPTERS.get(tp)
    if adapter is None:
        adapter = _ADAPTERS[tp] = TypeAdapter(tp)
    return adapter


def _summary(exc: ValidationError) -> str:
    items = exc.errors(include_input=False, include_url=False)
    parts = [f"{'.'.join(str(p) for p in i.get('loc', ()))}: {i.get('msg', 'invalid')}" for i in items[:3]]
    return "; ".join(parts) + (f" (+{len(items) - 3} more)" if len(items) > 3 else "")


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise InvalidResponse(
            "API response is not JSON",
            status_code=response.status_code,
            request_id=response.headers.get("X-Request-ID"),
        ) from exc


def _validate(tp: Any, payload: Any, response: httpx.Response) -> Any:
    try:
        return _adapter(tp).validate_python(payload)
    except ValidationError as exc:
        name = getattr(tp, "__name__", str(tp))
        raise InvalidResponse(
            f"API response does not match {name}: {_summary(exc)}",
            status_code=response.status_code,
            request_id=response.headers.get("X-Request-ID"),
        ) from exc


def _decode[T](tp: type[T], response: httpx.Response) -> T:
    return _validate(tp, _json(response), response)  # type: ignore[no-any-return]


def _decode_list[T](item: type[T], response: httpx.Response) -> list[T]:
    """Accept a JSON array or a ``Page`` object (the REST table does not fix every list shape)."""
    payload = _json(response)
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        payload = payload["items"]
    return _validate(list[item], payload, response)  # type: ignore[valid-type,no-any-return]


def _decode_page[T](item: type[T], response: httpx.Response) -> Page[T]:
    payload = _json(response)
    if isinstance(payload, list):
        payload = {"items": payload, "next_cursor": None}
    return _validate(Page[item], payload, response)  # type: ignore[valid-type,no-any-return]


#: Page size of the JSON catch-up reads of :meth:`BugCloneClient.stream_events` (the route allows 1..1000).
_EVENT_PAGE = 1000


def _decode_list_page[T](item: type[T], response: httpx.Response) -> ListPage[T]:
    """A ``Page`` (or bare array) as a :class:`ListPage`: a list that also carries ``next_cursor``."""
    page = _decode_page(item, response)
    return ListPage(page.items, page.next_cursor)


def _seg(value: str) -> str:
    """Encode one path segment; ids are opaque and must never alter the route."""
    text = str(value)
    if not text or text.strip() != text:
        raise ValidationFailedError("identifier must be a non-empty string without surrounding whitespace")
    return quote(text, safe="")


def _page_params(limit: int | None, cursor: str | None) -> dict[str, Any]:
    if limit is not None and not 1 <= limit <= 100:
        raise ValidationFailedError("limit must be between 1 and 100")
    return {"limit": limit, "cursor": cursor}


def _enum_value(value: Any) -> Any:
    """Query values: enums by value, strings as given (the server validates them)."""
    return getattr(value, "value", value)


def _status_name(value: Any) -> str | None:
    status = getattr(value, "status", None)
    if status is None:
        return None
    return str(getattr(status, "value", status))


def _create_body(body: BaseModel) -> dict[str, Any]:
    return body.model_dump(mode="json", exclude_none=True)


def _patch_body(body: BaseModel) -> dict[str, Any]:
    return body.model_dump(mode="json", exclude_unset=True)


def _with_key[M: BaseModel](body: M, explicit: str | None) -> tuple[M, str]:
    """Pick the idempotency key (explicit > body field > generated) and mirror it into the body field."""
    current = getattr(body, "idempotency_key", None)
    key = explicit or current or Transport.new_key()
    if "idempotency_key" in type(body).model_fields and current != key:
        body = body.model_copy(update={"idempotency_key": key})
    return body, key


def _predicate(value: str | PredicateText | None) -> PredicateText | None:
    if value is None or isinstance(value, PredicateText):
        return value
    return PredicateText(text=value)


class BugCloneClient:
    """Typed async client. Use as ``async with BugCloneClient() as client: ...``.

    ``base_url`` defaults to ``BUGCLONE_API_URL`` (``http://127.0.0.1:7460``); ``token`` defaults to
    ``BUGCLONE_TOKEN`` or ``{BUGCLONE_HOME}/token``. TLS certificates are always validated (pass a CA
    bundle path as ``verify`` for private CAs); plain HTTP to non-loopback hosts is refused unless
    ``allow_insecure_http`` (or ``BUGCLONE_ALLOW_INSECURE_HTTP=1``).
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        home: str | os.PathLike[str] | None = None,
        timeout: httpx.Timeout | float = DEFAULT_TIMEOUT,
        retry: RetryPolicy | None = None,
        verify: bool | str = True,
        allow_insecure_http: bool | None = None,
        http_client: httpx.AsyncClient | None = None,
        user_agent: str | None = None,
    ) -> None:
        if verify is False:
            raise ValidationFailedError("TLS certificate validation cannot be disabled; pass a CA bundle path")
        url = resolve_api_url(base_url)
        check_transport_security(url, allow_insecure_http=allow_insecure_http)
        self._t = Transport(
            url,
            resolve_token(token, home=home),
            timeout=timeout,
            retry=retry or RetryPolicy(),
            verify=verify,
            http_client=http_client,
            user_agent=user_agent,
        )

    @property
    def base_url(self) -> str:
        return self._t.base_url

    def __repr__(self) -> str:
        return f"BugCloneClient(base_url={self._t.base_url!r})"

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._t.aclose()

    # ---------------------------------------------------------------------------------- generic helpers
    async def paginate(
        self, fetch: Callable[..., Awaitable[PageLike[T]]], *args: Any, **kwargs: Any
    ) -> AsyncIterator[T]:
        """Iterate every item of a cursor-paginated list method, e.g. ``paginate(client.list_cases, pid)``.

        Works with every method that accepts ``cursor=`` and returns ``Page[T]`` or :class:`ListPage`.
        """
        cursor: str | None = kwargs.pop("cursor", None)
        seen: set[str] = set()
        while True:
            page = await fetch(*args, cursor=cursor, **kwargs)
            for item in page.items:
                yield item
            if not page.next_cursor or page.next_cursor in seen:
                return
            seen.add(page.next_cursor)
            cursor = page.next_cursor

    async def collect(
        self, fetch: Callable[..., Awaitable[PageLike[T]]], *args: Any, max_pages: int | None = None, **kwargs: Any
    ) -> ListPage[T]:
        """Read a cursor-paginated list into one :class:`ListPage`, e.g. ``collect(client.list_runs, case_id)``.

        Follows ``next_cursor`` from ``cursor=`` (default: the first page) until the last page, or for at most
        ``max_pages`` pages; the result's ``next_cursor`` is then the cursor that continues (``None`` when every
        page was read). Other keyword arguments (``limit=``, filters) are passed to every call.
        """
        if max_pages is not None and max_pages < 1:
            raise ValidationFailedError("max_pages must be at least 1")
        cursor: str | None = kwargs.pop("cursor", None)
        items: list[T] = []
        seen: set[str] = set()
        pages = 0
        while True:
            page = await fetch(*args, cursor=cursor, **kwargs)
            items.extend(page.items)
            pages += 1
            if not page.next_cursor or page.next_cursor in seen:
                return ListPage(items, None)
            if max_pages is not None and pages >= max_pages:
                return ListPage(items, page.next_cursor)
            seen.add(page.next_cursor)
            cursor = page.next_cursor

    async def _poll[R](
        self,
        resource: str,
        resource_id: str,
        fetch: Callable[[], Awaitable[R]],
        done: Callable[[R], bool],
        delay: Callable[[R], float],
        timeout: float | None,  # noqa: ASYNC109 - polling helper bounds itself with a deadline
    ) -> R:
        """Poll ``fetch`` until ``done``; raise :class:`WaitTimeout` (a ``TimeoutError``) after ``timeout``."""
        if timeout is not None and timeout < 0:
            raise ValidationFailedError("timeout must not be negative")
        last: R | None = None
        try:
            with anyio.fail_after(timeout) if timeout is not None else nullcontext():
                while True:
                    current = await fetch()
                    last = current
                    if done(current):
                        return current
                    await _sleep(delay(current))
        except TimeoutError as exc:
            if isinstance(exc, WaitTimeout):
                raise
            raise WaitTimeout(
                resource, resource_id, float(timeout or 0), last=last, last_status=_status_name(last)
            ) from None

    # ---------------------------------------------------------------------------------- health / identity
    async def healthz(self) -> HealthOut:
        """``GET /healthz``: process liveness."""
        return _decode(HealthOut, await self._t.request("GET", "/healthz"))

    async def readyz(self) -> ReadyOut:
        """``GET /readyz``: readiness; a 503 carrying ``ReadyOut`` is returned (``ready=false``), not raised."""
        response = await self._t.request("GET", "/readyz", ok_statuses=frozenset({503}), retryable=False)
        if response.status_code == 503:
            try:
                return ReadyOut.model_validate(response.json())
            except (ValueError, ValidationError):
                return ReadyOut(ready=False)
        return _decode(ReadyOut, response)

    async def me(self) -> MeOut:
        """``GET /me``: the authenticated principal and its roles."""
        return _decode(MeOut, await self._t.request("GET", f"{API_PREFIX}/me"))

    # ---------------------------------------------------------------------------------- tokens
    async def create_token(self, body: TokenCreate, *, idempotency_key: str | None = None) -> TokenOut:
        """``POST /tokens``. The plaintext ``token`` is returned exactly once."""
        response = await self._t.request(
            "POST", f"{API_PREFIX}/tokens", json=_create_body(body), idempotency_key=idempotency_key
        )
        return _decode(TokenOut, response)

    async def list_tokens(self, *, limit: int | None = None, cursor: str | None = None) -> ListPage[TokenOut]:
        """``GET /tokens`` (one page; ``.next_cursor`` continues, or use :meth:`paginate`)."""
        response = await self._t.request("GET", f"{API_PREFIX}/tokens", params=_page_params(limit, cursor))
        return _decode_list_page(TokenOut, response)

    async def revoke_token(self, token_id: str) -> None:
        """``DELETE /tokens/{id}``."""
        await self._t.request("DELETE", f"{API_PREFIX}/tokens/{_seg(token_id)}")

    # ---------------------------------------------------------------------------------- projects
    async def create_project(
        self,
        body: ProjectCreate | None = None,
        *,
        name: str | None = None,
        slug: str | None = None,
        profile: RunProfile | None = None,
        idempotency_key: str | None = None,
    ) -> ProjectOut:
        """``POST /projects``. Pass a ``ProjectCreate`` or ``name=``/``slug=``/``profile=``."""
        if body is None:
            if not name:
                raise ValidationFailedError("project name is required")
            fields: dict[str, Any] = {"name": name, "slug": slug}
            if profile is not None:
                fields["profile"] = profile
            body = ProjectCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        response = await self._t.request(
            "POST", f"{API_PREFIX}/projects", json=_create_body(body), idempotency_key=idempotency_key
        )
        return _decode(ProjectOut, response)

    async def list_projects(self, *, limit: int | None = None, cursor: str | None = None) -> Page[ProjectOut]:
        """``GET /projects`` (accessible projects only)."""
        response = await self._t.request("GET", f"{API_PREFIX}/projects", params=_page_params(limit, cursor))
        return _decode_page(ProjectOut, response)

    async def get_project(self, project_id: str) -> ProjectOut:
        """``GET /projects/{id}``."""
        return _decode(ProjectOut, await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}"))

    async def update_project(
        self, project_id: str, body: ProjectPatch, *, version: int, idempotency_key: str | None = None
    ) -> ProjectOut:
        """``PATCH /projects/{id}`` with ``If-Match: <version>`` (409 ``VersionConflict`` when stale)."""
        response = await self._t.request(
            "PATCH",
            f"{API_PREFIX}/projects/{_seg(project_id)}",
            json=_patch_body(body),
            headers={"If-Match": str(version)},
            idempotency_key=idempotency_key,
        )
        return _decode(ProjectOut, response)

    async def delete_project(self, project_id: str, *, idempotency_key: str | None = None) -> ApprovalOut:
        """``DELETE /projects/{id}`` → 202 with the DELETE_PROJECT approval a human must decide."""
        response = await self._t.request(
            "DELETE", f"{API_PREFIX}/projects/{_seg(project_id)}", idempotency_key=idempotency_key
        )
        return _decode(ApprovalOut, response)

    async def run_retention(
        self, project_id: str, *, dry_run: bool = False, idempotency_key: str | None = None
    ) -> RetentionRunOut:
        """``POST /projects/{id}/retention-runs`` (project owner): apply the retention policy now (FP-32).

        ``dry_run=True`` reports what would be deleted without deleting anything.
        """
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/retention-runs",
            json=_create_body(RetentionRunCreate(dry_run=dry_run)),
            idempotency_key=idempotency_key,
        )
        return _decode(RetentionRunOut, response)

    async def set_member(self, project_id: str, body: MemberSet, *, idempotency_key: str | None = None) -> MemberOut:
        """``POST /projects/{id}/members``."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/members",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(MemberOut, response)

    async def list_members(
        self, project_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> ListPage[MemberOut]:
        """``GET /projects/{id}/members`` (one page; ``.next_cursor`` continues)."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/projects/{_seg(project_id)}/members", params=_page_params(limit, cursor)
        )
        return _decode_list_page(MemberOut, response)

    async def remove_member(self, project_id: str, principal_id: str) -> None:
        """``DELETE /projects/{id}/members/{principal}``."""
        await self._t.request("DELETE", f"{API_PREFIX}/projects/{_seg(project_id)}/members/{_seg(principal_id)}")

    # ---------------------------------------------------------------------------------- sources
    async def create_source(
        self, project_id: str, body: SourceCreate, *, idempotency_key: str | None = None
    ) -> SourceOut:
        """``POST /projects/{id}/sources`` (git revision snapshot; no code is executed)."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/sources",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(SourceOut, response)

    async def list_sources(
        self, project_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[SourceOut]:
        """``GET /projects/{id}/sources``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/projects/{_seg(project_id)}/sources", params=_page_params(limit, cursor)
        )
        return _decode_page(SourceOut, response)

    async def get_source(self, source_id: str) -> SourceOut:
        """``GET /sources/{id}``."""
        return _decode(SourceOut, await self._t.request("GET", f"{API_PREFIX}/sources/{_seg(source_id)}"))

    # ---------------------------------------------------------------------------------- artifacts
    async def upload_artifact(
        self,
        project_id: str,
        file: str | os.PathLike[str] | bytes | IO[bytes],
        *,
        role: ArtifactRole | str,
        media_type: str | None = None,
        filename: str | None = None,
        idempotency_key: str | None = None,
    ) -> ArtifactOut:
        """``POST /projects/{id}/artifacts`` (multipart). The server quarantines, validates and scans it.

        ``file`` may be a path, raw bytes or a binary file object. Paths and seekable objects are
        re-read on retry; non-seekable streams are sent once (never retried).
        """
        role_value = ArtifactRole(role).value
        retryable = True
        if isinstance(file, (bytes, bytearray)):
            data = bytes(file)
            name = filename or "upload.bin"

            def opener() -> tuple[IO[bytes] | bytes, Callable[[], None]]:
                return data, lambda: None

        elif isinstance(file, (str, os.PathLike)):
            path = Path(file)
            if not await anyio.Path(path).is_file():
                raise ValidationFailedError("upload path is not a regular file")
            name = filename or path.name

            def opener() -> tuple[IO[bytes] | bytes, Callable[[], None]]:
                fh = open(path, "rb")  # closed by the cleanup callback after each attempt
                return fh, fh.close

        else:
            stream = file
            name = filename or Path(getattr(stream, "name", "upload.bin")).name
            seekable = bool(getattr(stream, "seekable", lambda: False)())
            start = stream.tell() if seekable else 0
            retryable = seekable

            def opener() -> tuple[IO[bytes] | bytes, Callable[[], None]]:
                if seekable:
                    stream.seek(start)
                return stream, lambda: None

        part_type = media_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        cleanups: list[Callable[[], None]] = []

        def body() -> dict[str, Any]:
            while cleanups:
                cleanups.pop()()
            content, cleanup = opener()
            cleanups.append(cleanup)
            form: dict[str, str] = {"role": role_value}
            if media_type:
                form["media_type"] = media_type
            return {"files": {"file": (name, content, part_type)}, "data": form}

        try:
            response = await self._t.request(
                "POST",
                f"{API_PREFIX}/projects/{_seg(project_id)}/artifacts",
                body=body,
                idempotency_key=idempotency_key,
                retryable=None if retryable else False,
            )
        finally:
            while cleanups:
                cleanups.pop()()
        return _decode(ArtifactOut, response)

    async def list_project_artifacts(
        self,
        project_id: str,
        *,
        role: ArtifactRole | str | None = None,
        status: ArtifactStatus | str | None = None,
        classification: DataClassification | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[ArtifactOut]:
        """``GET /projects/{id}/artifacts?role=&status=&classification=`` (default: every status except DELETED)."""
        params = {
            **_page_params(limit, cursor),
            "role": _enum_value(role),
            "status": _enum_value(status),
            "classification": _enum_value(classification),
        }
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/artifacts", params=params)
        return _decode_page(ArtifactOut, response)

    async def get_artifact(self, artifact_id: str) -> ArtifactOut:
        """``GET /artifacts/{id}`` (sanitized metadata)."""
        return _decode(ArtifactOut, await self._t.request("GET", f"{API_PREFIX}/artifacts/{_seg(artifact_id)}"))

    async def get_masked_artifact_view(self, artifact_id: str) -> MaskedArtifactViewOut:
        """``GET /artifacts/{id}/masked-view``: a JSON dataset/evidence artifact as the caller's role may see it.

        Values above the role's ``max_visible_level`` are masked (never hashed); ``secret`` values always are.
        The read is audited.
        """
        response = await self._t.request("GET", f"{API_PREFIX}/artifacts/{_seg(artifact_id)}/masked-view")
        return _decode(MaskedArtifactViewOut, response)

    async def create_download_link(self, artifact_id: str, *, idempotency_key: str | None = None) -> DownloadLinkOut:
        """``POST /artifacts/{id}/download-link`` → short-lived signed link.

        The API returns a server-relative path (``/api/v1/artifacts/{id}/download?token=...``); the returned
        ``url`` is resolved against this client's API origin so it can be handed to any HTTP client. A link to
        another origin is refused (``ValidationFailedError``).
        """
        response = await self._t.request(
            "POST", f"{API_PREFIX}/artifacts/{_seg(artifact_id)}/download-link", idempotency_key=idempotency_key
        )
        link = _decode(DownloadLinkOut, response)
        return link.model_copy(update={"url": resolve_link(self._t.base_url, link.url)})

    def _download_target(self, artifact_id: str, token: str | None, link: DownloadLinkOut | None) -> dict[str, Any]:
        if token is not None:
            return {"path": f"{API_PREFIX}/artifacts/{_seg(artifact_id)}/download", "params": {"token": token}}
        assert link is not None
        return {"path": "", "absolute_url": resolve_link(self._t.base_url, link.url)}

    async def _download_stream(
        self, artifact_id: str, token: str | None, sink: Callable[[bytes], Awaitable[Any]], max_bytes: int
    ) -> int:
        link = None if token is not None else await self.create_download_link(artifact_id)
        target = self._download_target(artifact_id, token, link)
        total = 0
        async with self._t.stream(
            "GET",
            target["path"],
            params=target.get("params"),
            absolute_url=target.get("absolute_url"),
            headers={"Accept": "*/*"},
        ) as response:
            async for chunk in response.aiter_bytes(_CHUNK):
                total += len(chunk)
                if total > max_bytes:
                    raise ValidationFailedError("download exceeds the configured size limit")
                await sink(chunk)
        return total

    async def download_artifact(
        self, artifact_id: str, *, token: str | None = None, max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES
    ) -> bytes:
        """``GET /artifacts/{id}/download?token=`` into memory (a download link is created when no token)."""
        chunks: list[bytes] = []

        async def collect(chunk: bytes) -> None:
            chunks.append(chunk)

        await self._download_stream(artifact_id, token, collect, max_bytes)
        return b"".join(chunks)

    async def download_artifact_prefix(
        self, artifact_id: str, max_bytes: int, *, token: str | None = None
    ) -> tuple[bytes, bool]:
        """At most ``max_bytes`` of an artifact as ``(prefix, truncated)``: reading stops at the cap.

        For previews (e.g. MCP resources): unlike :meth:`download_artifact`, a larger artifact is not an error,
        and the rest is never transferred into memory. A download link is created when no ``token`` is given.
        """
        if max_bytes < 0:
            raise ValidationFailedError("max_bytes must be >= 0")
        link = None if token is not None else await self.create_download_link(artifact_id)
        target = self._download_target(artifact_id, token, link)
        chunks: list[bytes] = []
        total = 0
        truncated = False
        async with self._t.stream(
            "GET",
            target["path"],
            params=target.get("params"),
            absolute_url=target.get("absolute_url"),
            headers={"Accept": "*/*"},
        ) as response:
            async for chunk in response.aiter_bytes(_CHUNK):
                room = max_bytes - total
                if len(chunk) > room:
                    chunks.append(chunk[:room])
                    total += room
                    truncated = True
                    break
                chunks.append(chunk)
                total += len(chunk)
        return b"".join(chunks), truncated

    async def download_artifact_to(
        self,
        artifact_id: str,
        dest: str | os.PathLike[str],
        *,
        token: str | None = None,
        max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
        overwrite: bool = False,
    ) -> Path:
        """Stream an artifact to ``dest`` (written to ``<dest>.part`` then renamed)."""
        target = anyio.Path(dest)
        if await target.exists() and not overwrite:
            raise ValidationFailedError("destination exists; pass overwrite=True to replace it")
        await target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        try:
            async with await anyio.open_file(part, "wb") as fh:
                await self._download_stream(artifact_id, token, fh.write, max_bytes)
            await part.replace(target)
        finally:
            if await part.exists():
                await part.unlink()
        return Path(target)

    # ---------------------------------------------------------------------------------- cases
    async def create_case(
        self,
        project_id: str,
        title: str | CaseCreate,
        expected: str | PredicateText | None = None,
        observed: str | PredicateText | None = None,
        source_id: str | None = None,
        *,
        description: str | None = None,
        category: CaseCategory | None = None,
        data_mode: DataMode | None = None,
        run_profile: RunProfile | None = None,
        budgets: Budgets | None = None,
        external_provider_allowed: bool | None = None,
        idempotency_key: str | None = None,
    ) -> CaseOut:
        """``POST /projects/{id}/cases``. Pass a ``CaseCreate`` or the title and predicates directly."""
        if isinstance(title, CaseCreate):
            body = title
        else:
            fields: dict[str, Any] = {
                "title": title,
                "expected": _predicate(expected),
                "observed": _predicate(observed),
                "source_id": source_id,
                "description": description,
                "category": category,
                "data_mode": data_mode,
                "run_profile": run_profile,
                "budgets": budgets,
                "external_provider_allowed": external_provider_allowed,
            }
            body = CaseCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/projects/{_seg(project_id)}/cases", json=_create_body(body), idempotency_key=key
        )
        return _decode(CaseOut, response)

    async def list_cases(
        self,
        project_id: str,
        *,
        state: CaseState | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[CaseOut]:
        """``GET /projects/{id}/cases?state=``."""
        params = {**_page_params(limit, cursor), "state": state}
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/cases", params=params)
        return _decode_page(CaseOut, response)

    async def get_case(self, case_id: str) -> CaseOut:
        """``GET /cases/{id}``."""
        return _decode(CaseOut, await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}"))

    async def update_case(self, case_id: str, body: CasePatch, *, idempotency_key: str | None = None) -> CaseOut:
        """``PATCH /cases/{id}`` (``expected_version`` guards against lost updates)."""
        response = await self._t.request(
            "PATCH", f"{API_PREFIX}/cases/{_seg(case_id)}", json=_patch_body(body), idempotency_key=idempotency_key
        )
        return _decode(CaseOut, response)

    async def delete_case(self, case_id: str, *, idempotency_key: str | None = None) -> ApprovalOut:
        """``DELETE /cases/{id}`` → 202 with the DELETE_CASE approval a human must decide."""
        response = await self._t.request(
            "DELETE", f"{API_PREFIX}/cases/{_seg(case_id)}", idempotency_key=idempotency_key
        )
        return _decode(ApprovalOut, response)

    async def attach_artifact(
        self,
        case_id: str,
        body: CaseAttach | str,
        role: ArtifactRole | str | None = None,
        *,
        locator: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> CaseArtifactOut:
        """``POST /cases/{id}/artifacts``. ``body`` is a ``CaseAttach`` or an artifact id; the role
        defaults to the artifact's own role."""
        if isinstance(body, str):
            resolved_role = ArtifactRole(role) if role is not None else (await self.get_artifact(body)).role
            body = CaseAttach(artifact_id=body, role=resolved_role, locator=locator)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/cases/{_seg(case_id)}/artifacts",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(CaseArtifactOut, response)

    async def attach(self, case_id: str, artifact_id: str, role: ArtifactRole | str | None = None) -> CaseArtifactOut:
        """Shorthand for :meth:`attach_artifact` (§10.3 example)."""
        return await self.attach_artifact(case_id, artifact_id, role)

    async def list_case_artifacts(
        self, case_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> ListPage[CaseArtifactOut]:
        """``GET /cases/{id}/artifacts`` (one page; ``.next_cursor`` continues, or use :meth:`paginate`)."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/cases/{_seg(case_id)}/artifacts", params=_page_params(limit, cursor)
        )
        return _decode_list_page(CaseArtifactOut, response)

    async def analyze_case(self, case_id: str, *, idempotency_key: str | None = None) -> AnalysisOut:
        """``POST /cases/{id}/analyze``: observations, hypotheses, missing inputs and a proposed plan."""
        response = await self._t.request(
            "POST", f"{API_PREFIX}/cases/{_seg(case_id)}/analyze", idempotency_key=idempotency_key
        )
        return _decode(AnalysisOut, response)

    async def list_conflicts(self, case_id: str, *, unresolved_only: bool = False) -> list[EvidenceConflict]:
        """Evidence conflicts of a case (FT-06), read from :meth:`get_analysis` (``AnalysisOut.conflicts``).

        ``unresolved_only`` keeps the conflicts a human has not resolved yet; ``blocking`` ones withhold planning.
        """
        conflicts = (await self.get_analysis(case_id)).conflicts
        return [c for c in conflicts if not c.resolved] if unresolved_only else list(conflicts)

    async def resolve_conflict(
        self,
        case_id: str,
        conflict_id: str,
        body: ConflictResolutionCreate | None = None,
        *,
        trusted: ConflictTrust | None = None,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> ConflictResolutionOut:
        """``POST /cases/{id}/conflicts/{conflict_id}/resolution``: a human states which modality to trust
        (``visual``, ``machine``, ``reported`` or ``both``). Recorded as a ``REPORTED`` observation; it never
        sets a verdict. Service principals are refused by the server."""
        if body is None:
            if trusted is None:
                raise ValidationFailedError("trusted is required (visual, machine, reported or both)")
            body = ConflictResolutionCreate(
                trusted=trusted, note=note, idempotency_key=idempotency_key or Transport.new_key()
            )
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/cases/{_seg(case_id)}/conflicts/{_seg(conflict_id)}/resolution",
            json=_create_body(body),
            idempotency_key=key,
        )
        return _decode(ConflictResolutionOut, response)

    async def get_analysis(self, case_id: str) -> AnalysisOut:
        """``GET /cases/{id}/analysis``."""
        return _decode(AnalysisOut, await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}/analysis"))

    async def list_observations(
        self, case_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Observation]:
        """``GET /cases/{id}/observations``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/cases/{_seg(case_id)}/observations", params=_page_params(limit, cursor)
        )
        return _decode_page(Observation, response)

    async def list_hypotheses(
        self, case_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Hypothesis]:
        """``GET /cases/{id}/hypotheses``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/cases/{_seg(case_id)}/hypotheses", params=_page_params(limit, cursor)
        )
        return _decode_page(Hypothesis, response)

    async def submit_plan(
        self, case_id: str, plan: PlanSubmit | TestPlan, *, idempotency_key: str | None = None
    ) -> AnalysisOut:
        """``POST /cases/{id}/plans``: submit a human-written plan; a LAUNCH_PLAN approval is requested."""
        body = plan if isinstance(plan, PlanSubmit) else PlanSubmit(plan=plan)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/cases/{_seg(case_id)}/plans",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(AnalysisOut, response)

    # ---------------------------------------------------------------------------------- runs
    async def start_run(
        self,
        case_id: str,
        body: RunCreate | None = None,
        *,
        kind: RunKind | None = None,
        data_mode: DataMode | str | None = None,
        plan_id: str | None = None,
        profile: RunProfile | None = None,
        budgets: Budgets | None = None,
        reference_dataset_artifact_id: str | None = None,
        reason: str | None = None,
        idempotency_key: str | None = None,
    ) -> RunOut:
        """``POST /cases/{id}/runs`` → 202 ``RunOut`` job handle (same key + same request → same run)."""
        if body is None:
            fields: dict[str, Any] = {
                "kind": kind,
                "data_mode": DataMode(data_mode) if data_mode is not None else None,
                "plan_id": plan_id,
                "profile": profile,
                "budgets": budgets,
                "reference_dataset_artifact_id": reference_dataset_artifact_id,
                "reason": reason,
                "idempotency_key": idempotency_key or Transport.new_key(),
            }
            body = RunCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/cases/{_seg(case_id)}/runs", json=_create_body(body), idempotency_key=key
        )
        return _decode(RunOut, response)

    async def get_run(self, run_id: str) -> RunOut:
        """``GET /runs/{id}``: status, verdict, progress, budget, waiting reasons."""
        return _decode(RunOut, await self._t.request("GET", f"{API_PREFIX}/runs/{_seg(run_id)}"))

    async def list_runs(self, case_id: str, *, limit: int | None = None, cursor: str | None = None) -> Page[RunOut]:
        """``GET /cases/{id}/runs``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/cases/{_seg(case_id)}/runs", params=_page_params(limit, cursor)
        )
        return _decode_page(RunOut, response)

    async def list_project_runs(
        self,
        project_id: str,
        *,
        status: RunStatus | str | None = None,
        kind: RunKind | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[RunOut]:
        """``GET /projects/{id}/runs?status=&kind=`` (newest first)."""
        params = {**_page_params(limit, cursor), "status": _enum_value(status), "kind": _enum_value(kind)}
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/runs", params=params)
        return _decode_page(RunOut, response)

    async def list_run_events(
        self, run_id: str, *, after: int = 0, limit: int | None = None, cursor: str | None = None
    ) -> ListPage[RunEventOut]:
        """``GET /runs/{id}/events?after=N&limit=M`` (JSON): one page of events with ``seq > after``.

        ``limit`` is 1..1000 (server default 100). ``next_cursor`` is the last returned sequence number when more
        events exist; passing it back as ``cursor`` (or via :meth:`paginate`) continues after it.
        """
        if limit is not None and not 1 <= limit <= 1000:
            raise ValidationFailedError("limit must be between 1 and 1000")
        start = after
        if cursor is not None:
            if not cursor.isdigit():
                raise ValidationFailedError("run event cursor must be a sequence number")
            start = int(cursor)
        response = await self._t.request(
            "GET", f"{API_PREFIX}/runs/{_seg(run_id)}/events", params={"after": start, "limit": limit}
        )
        return _decode_list_page(RunEventOut, response)

    async def stream_events(
        self,
        run_id: str,
        *,
        after: int | None = None,
        follow: bool = True,
        max_reconnects: int = 10,
        reconnect_delay: float = 1.0,
    ) -> AsyncIterator[RunEventOut]:
        """Follow ``GET /runs/{id}/events`` over SSE, yielding events with ``seq > after`` in order.

        Disconnects are resumed with ``Last-Event-ID`` (NFR-04) and duplicates are dropped. If the
        resume cursor expired (HTTP 409/410) the client catches up through the JSON endpoint
        (``?after=N``) and continues. A server answering with JSON instead of SSE is polled. The
        iterator ends after a ``run_terminal`` event, or when the server closes the stream and
        ``follow`` is false.
        """
        last = after
        failures = 0
        delay = reconnect_delay
        path = f"{API_PREFIX}/runs/{_seg(run_id)}/events"
        while True:
            headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
            if last is not None:
                headers["Last-Event-ID"] = str(last)
            polled = False
            try:
                async with self._t.stream(
                    "GET", path, headers=headers, stream_timeout=httpx.Timeout(30.0, connect=5.0, read=SSE_READ_TIMEOUT)
                ) as response:
                    if "text/event-stream" not in response.headers.get("content-type", ""):
                        polled = True
                        raw = await response.aread()
                        try:
                            payload = json.loads(raw)
                        except ValueError as exc:
                            raise InvalidResponse("run events response is neither SSE nor JSON") from exc
                        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                            payload = payload["items"]
                        events = _validate(list[RunEventOut], payload, response)
                        for event in sorted(events, key=lambda e: e.seq):
                            if last is None or event.seq > last:
                                last = event.seq
                                yield event
                                if event.event_type == RunEventType.RUN_TERMINAL:
                                    return
                    else:
                        async for sse in aiter_sse(response.aiter_lines()):
                            if sse.retry is not None:
                                delay = max(0.1, sse.retry / 1000)
                            if not sse.data:
                                continue
                            try:
                                event = RunEventOut.model_validate_json(sse.data)
                            except ValidationError as exc:
                                raise InvalidResponse(f"malformed run event: {_summary(exc)}") from exc
                            failures = 0
                            if last is not None and event.seq <= last:
                                continue
                            last = event.seq
                            yield event
                            if event.event_type == RunEventType.RUN_TERMINAL:
                                return
            except (Gone, Conflict):
                if last is None:
                    raise
                polled = True
                async for event in self.paginate(self.list_run_events, run_id, after=last, limit=_EVENT_PAGE):
                    if event.seq > last:
                        last = event.seq
                        yield event
                        if event.event_type == RunEventType.RUN_TERMINAL:
                            return
            except (httpx.TransportError, ConnectionFailed, ServerUnavailable, ServerError):
                failures += 1
                if failures > max_reconnects:
                    raise ServerUnavailable("run event stream lost; reconnect attempts exhausted") from None
                await _sleep(delay)
                continue
            if not follow:
                return
            run = await self.get_run(run_id)
            if is_run_terminal(run.status):
                # The stream closed without a terminal event (e.g. retention): catch up and stop.
                async for event in self.paginate(self.list_run_events, run_id, after=last or 0, limit=_EVENT_PAGE):
                    if last is None or event.seq > last:
                        last = event.seq
                        yield event
                return
            await _sleep(max(0.5, min(run.next_poll_seconds, 30)) if polled else delay)

    def events(self, run_id: str, *, from_sequence: int = 0, follow: bool = True) -> AsyncIterator[RunEventOut]:
        """§10.3 spelling of :meth:`stream_events`: ``async for event in client.events(run_id, from_sequence=0)``."""
        return self.stream_events(run_id, after=from_sequence, follow=follow)

    async def cancel_run(self, run_id: str, *, idempotency_key: str | None = None) -> RunOut:
        """``POST /runs/{id}/cancel``: idempotent acknowledgement; the actual state changes asynchronously."""
        response = await self._t.request(
            "POST", f"{API_PREFIX}/runs/{_seg(run_id)}/cancel", idempotency_key=idempotency_key
        )
        return _decode(RunOut, response)

    async def retry_run(self, run_id: str, body: RunRetry | str, *, idempotency_key: str | None = None) -> RunOut:
        """``POST /runs/{id}/retry``. ``body`` is a ``RunRetry`` or a reason string."""
        if isinstance(body, str):
            body = RunRetry(reason=body, idempotency_key=idempotency_key or Transport.new_key())
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/runs/{_seg(run_id)}/retry", json=_create_body(body), idempotency_key=key
        )
        return _decode(RunOut, response)

    async def resume_run(
        self, run_id: str, body: RunResume | str | None = None, *, idempotency_key: str | None = None
    ) -> RunOut:
        """``POST /runs/{id}/resume`` → 202: continue a ``WAITING_INPUT`` run after the missing input was supplied.

        ``body`` is a ``RunResume`` or the reason (what was supplied; audited). 409 ``Conflict`` when the run is
        not waiting for input; repeating the request for the same pause is idempotent.
        """
        request = RunResume(reason=body) if isinstance(body, str) else (body or RunResume())
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/runs/{_seg(run_id)}/resume",
            json=_create_body(request),
            idempotency_key=idempotency_key,
        )
        return _decode(RunOut, response)

    async def get_run_datasets(self, run_id: str) -> DatasetOut:
        """``GET /runs/{id}/datasets``: candidate metrics (never raw values)."""
        return _decode(DatasetOut, await self._t.request("GET", f"{API_PREFIX}/runs/{_seg(run_id)}/datasets"))

    async def list_oracle_results(
        self, run_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[OracleResult]:
        """``GET /runs/{id}/oracle-results``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/runs/{_seg(run_id)}/oracle-results", params=_page_params(limit, cursor)
        )
        return _decode_page(OracleResult, response)

    async def get_report(self, run_id: str) -> ReportOut:
        """``GET /runs/{id}/report``: scoped reproduction report."""
        return _decode(ReportOut, await self._t.request("GET", f"{API_PREFIX}/runs/{_seg(run_id)}/report"))

    async def wait_for_run(
        self,
        run_id: str,
        *,
        timeout: float | None = None,  # noqa: ASYNC109 - polling helper bounds itself with anyio.fail_after
        poll_interval: float | None = None,
        stop_on: Callable[[RunOut], bool] | None = None,
    ) -> RunOut:
        """Poll until the run is terminal (or ``stop_on(run)``).

        Raises :class:`~bugclone_sdk.errors.WaitTimeout` (a ``TimeoutError``) after ``timeout`` seconds; the run
        keeps going on the server.
        """
        return await self._poll(
            "run",
            run_id,
            lambda: self.get_run(run_id),
            lambda run: is_run_terminal(run.status) or (stop_on is not None and stop_on(run)),
            lambda run: poll_interval if poll_interval is not None else max(0.5, min(run.next_poll_seconds, 30)),
            timeout,
        )

    # ---------------------------------------------------------------------------------- approvals
    async def list_case_approvals(
        self,
        case_id: str,
        *,
        status: ApprovalStatus | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        approval_type: ApprovalType | str | None = None,
    ) -> ListPage[ApprovalOut]:
        """``GET /cases/{id}/approvals?status=&approval_type=``: one page of the case's (and its runs') approvals.

        Newest first; ``status`` filters on the effective status (expiry applied) and ``approval_type`` on the
        type, both on the server. The page is filtered again locally, so an older API that ignores a filter
        still yields only matching items (that page may then hold fewer than ``limit`` items).
        """
        wanted = ApprovalStatus(str(_enum_value(status)).upper()) if status is not None else None
        kind = ApprovalType(str(_enum_value(approval_type)).upper()) if approval_type is not None else None
        params = {
            **_page_params(limit, cursor),
            "status": wanted.value if wanted else None,
            "approval_type": kind.value if kind else None,
        }
        response = await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}/approvals", params=params)
        page = _decode_list_page(ApprovalOut, response)
        if wanted is None and kind is None:
            return page
        matching = [
            a for a in page if (wanted is None or a.status == wanted) and (kind is None or a.approval_type == kind)
        ]
        return ListPage(matching, page.next_cursor)

    async def list_project_approvals(
        self,
        project_id: str,
        *,
        status: ApprovalStatus | str | None = None,
        approval_type: ApprovalType | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[ApprovalOut]:
        """``GET /projects/{id}/approvals?status=&approval_type=``: the project's approval inbox (effective status)."""
        params = {
            **_page_params(limit, cursor),
            "status": _enum_value(status),
            "approval_type": _enum_value(approval_type),
        }
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/approvals", params=params)
        return _decode_page(ApprovalOut, response)

    async def get_approval(self, approval_id: str) -> ApprovalOut:
        """``GET /approvals/{id}``."""
        return _decode(ApprovalOut, await self._t.request("GET", f"{API_PREFIX}/approvals/{_seg(approval_id)}"))

    async def decide_approval(
        self, approval_id: str, body: ApprovalDecision, *, idempotency_key: str | None = None
    ) -> ApprovalOut:
        """``POST /approvals/{id}/decide``: human decision bound to the reviewed scope hash.

        Service principals are always refused by the server; the CLI only calls this after an
        interactive review.
        """
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/approvals/{_seg(approval_id)}/decide",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(ApprovalOut, response)

    # ---------------------------------------------------------------------------------- capsules
    async def request_capsule(
        self,
        run_id: str,
        body: CapsuleCreate | None = None,
        *,
        variant: CapsuleVariant | None = None,
        include_source: bool | None = None,
        idempotency_key: str | None = None,
    ) -> CapsuleOut:
        """``POST /runs/{id}/capsules`` → 202 ``CapsuleOut``; may raise ``ApprovalRequired``."""
        if body is None:
            fields: dict[str, Any] = {
                "variant": variant,
                "include_source": include_source,
                "idempotency_key": idempotency_key or Transport.new_key(),
            }
            body = CapsuleCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/runs/{_seg(run_id)}/capsules", json=_create_body(body), idempotency_key=key
        )
        return _decode(CapsuleOut, response)

    async def get_capsule(self, capsule_id: str) -> CapsuleOut:
        """``GET /capsules/{id}``: manifest/status, verified digest, artifact id."""
        return _decode(CapsuleOut, await self._t.request("GET", f"{API_PREFIX}/capsules/{_seg(capsule_id)}"))

    async def get_capsule_manifest(self, capsule_id: str) -> CapsuleManifestOut:
        """``GET /capsules/{id}/manifest`` → ``{manifest_hash, manifest}`` (409 ``Conflict`` until it is built)."""
        response = await self._t.request("GET", f"{API_PREFIX}/capsules/{_seg(capsule_id)}/manifest")
        return _decode(CapsuleManifestOut, response)

    async def wait_for_capsule(
        self,
        capsule_id: str,
        *,
        timeout: float | None = None,  # noqa: ASYNC109 - polling helper bounds itself with anyio.fail_after
        poll_interval: float = 2.0,
    ) -> CapsuleOut:
        """Poll until the capsule has an artifact, is blocked/revoked, or waits for an approval.

        Raises :class:`~bugclone_sdk.errors.WaitTimeout` (a ``TimeoutError``) after ``timeout`` seconds.
        """

        def settled(capsule: CapsuleOut) -> bool:
            return bool(
                capsule.artifact_id
                or capsule.pending_approval_id
                or capsule.revoked
                or capsule.verification_state == CapsuleVerificationState.BLOCKED
            )

        return await self._poll(
            "capsule", capsule_id, lambda: self.get_capsule(capsule_id), settled, lambda _: poll_interval, timeout
        )

    async def get_signing_key(self) -> SigningKeyOut:
        """``GET /capsules/signing-key``: the public half of the deployment's capsule signing key.

        Keep it to verify capsules offline (:func:`bugclone_sdk.signing.verify_capsule_signature`). An API that
        predates contracts 0.11 answers 404 ``NotFound``.
        """
        return _decode(SigningKeyOut, await self._t.request("GET", f"{API_PREFIX}/capsules/signing-key"))

    async def verify_capsule_signature(self, capsule_id: str, *, key: KeySource | None = None) -> SignatureCheck:
        """Check the Ed25519 signature of a capsule's stored manifest against the deployment's signing key.

        The manifest is hashed as served (raw JSON, not re-serialized) and must also match the capsule's recorded
        ``manifest_hash``. ``key`` is a pinned :class:`SigningKeyOut` (or its JSON / PEM); without it the key is
        fetched with :meth:`get_signing_key`. Verification runs locally (``cryptography`` required).
        """
        capsule = await self.get_capsule(capsule_id)
        response = await self._t.request("GET", f"{API_PREFIX}/capsules/{_seg(capsule_id)}/manifest")
        envelope = _json(response)
        if not isinstance(envelope, dict) or not isinstance(envelope.get("manifest"), dict):
            raise InvalidResponse(
                "capsule manifest response is not a {manifest_hash, manifest} object",
                status_code=response.status_code,
                request_id=response.headers.get("X-Request-ID"),
            )
        signing_key = key if key is not None else await self.get_signing_key()
        return verify_capsule_signature(envelope, signing_key, expected_manifest_hash=capsule.manifest_hash)

    async def download_capsule(self, capsule_id: str, dest: str | os.PathLike[str], *, overwrite: bool = False) -> Path:
        """Download a capsule ``.bcz`` once its ``EXPORT_CAPSULE`` approval allows it (the download consumes it).

        The decision follows the export approval's *status* (the API keeps ``pending_approval_id`` after the
        decision): ``PENDING`` raises ``ApprovalRequired`` (with ``approval_id``), ``APPROVED`` downloads,
        ``REJECTED`` raises ``PolicyDenied``, ``EXPIRED``/``SUPERSEDED`` raise ``ApprovalInvalid`` and
        ``CONSUMED`` (the single-use approval was already used) raises ``Conflict``: request a new export with
        :meth:`request_capsule`. A revoked or privacy-blocked capsule raises ``PolicyDenied``; a capsule without
        an export request or not built yet raises ``Conflict``.
        """
        capsule = await self.get_capsule(capsule_id)
        if capsule.revoked:
            raise PolicyDenied("capsule was revoked", status_code=403, details={"capsule_id": capsule.id})
        if capsule.export_gate == ExportGate.BLOCKED or capsule.verification_state == CapsuleVerificationState.BLOCKED:
            raise PolicyDenied(
                "capsule export is blocked by the privacy/verification gate",
                status_code=403,
                details={
                    "capsule_id": capsule.id,
                    "export_gate": capsule.export_gate.value,
                    "verification_state": capsule.verification_state.value,
                },
            )
        if not capsule.pending_approval_id:
            raise Conflict(
                "capsule export has not been requested; call request_capsule first",
                status_code=409,
                details={"capsule_id": capsule.id},
            )
        approval = await self.get_approval(capsule.pending_approval_id)
        details: dict[str, Any] = {
            "approval_id": approval.id,
            "capsule_id": capsule.id,
            "approval_status": approval.status.value,
        }
        if approval.status == ApprovalStatus.PENDING:
            raise ApprovalRequired("capsule export requires human approval", status_code=403, details=details)
        if approval.status == ApprovalStatus.REJECTED:
            raise PolicyDenied("the capsule export approval was rejected", status_code=403, details=details)
        if approval.status == ApprovalStatus.EXPIRED:
            raise ApprovalInvalid(
                "the capsule export approval expired; request a new export",
                status_code=403,
                code=ErrorCode.APPROVAL_EXPIRED,
                details=details,
            )
        if approval.status == ApprovalStatus.SUPERSEDED:
            raise ApprovalInvalid(
                "the capsule export approval was superseded; request a new export",
                status_code=403,
                code=ErrorCode.APPROVAL_SCOPE_MISMATCH,
                details=details,
            )
        if approval.status == ApprovalStatus.CONSUMED:
            raise Conflict(
                "the single-use capsule export approval was already used; request a new export",
                status_code=409,
                details=details,
            )
        if not capsule.artifact_id:
            raise Conflict("capsule is not built yet", status_code=409, details=details)
        return await self.download_artifact_to(capsule.artifact_id, dest, overwrite=overwrite)

    async def replay_capsule(
        self,
        capsule_id: str,
        body: ReplayRequest | None = None,
        *,
        profile: RunProfile | None = None,
        source_id: str | None = None,
        repetitions: int | None = None,
        idempotency_key: str | None = None,
    ) -> RunOut:
        """``POST /capsules/{id}/replays`` → 202 new replay run."""
        if body is None:
            fields: dict[str, Any] = {
                "profile": profile,
                "source_id": source_id,
                "repetitions": repetitions,
                "idempotency_key": idempotency_key or Transport.new_key(),
            }
            body = ReplayRequest.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/capsules/{_seg(capsule_id)}/replays", json=_create_body(body), idempotency_key=key
        )
        return _decode(RunOut, response)

    async def verify_fix(
        self, capsule_id: str, body: VerifyFixRequest | str, *, idempotency_key: str | None = None
    ) -> RunOut:
        """``POST /capsules/{id}/verify-fix`` → 202 run comparing an approved patched source."""
        if isinstance(body, str):
            body = VerifyFixRequest(source_id=body, idempotency_key=idempotency_key or Transport.new_key())
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/capsules/{_seg(capsule_id)}/verify-fix", json=_create_body(body), idempotency_key=key
        )
        return _decode(RunOut, response)

    # ---------------------------------------------------------------------------------- integrations
    async def import_github_issue(self, body: GithubIssueImport, *, idempotency_key: str | None = None) -> CaseOut:
        """``POST /integrations/github/issues/import`` → case draft."""
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/integrations/github/issues/import", json=_create_body(body), idempotency_key=key
        )
        return _decode(CaseOut, response)

    async def publish_github_issue(
        self, body: GithubIssuePublish, *, idempotency_key: str | None = None
    ) -> ApprovalOut:
        """``POST /integrations/github/issues/publish`` → PUBLISH_ISSUE approval (nothing is posted before it)."""
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/integrations/github/issues/publish", json=_create_body(body), idempotency_key=key
        )
        return _decode(ApprovalOut, response)

    async def configure_integration(
        self, project_id: str, provider: str, body: IntegrationConfig, *, idempotency_key: str | None = None
    ) -> IntegrationOut:
        """``PUT /projects/{id}/integrations/{provider}`` (secrets only as references)."""
        response = await self._t.request(
            "PUT",
            f"{API_PREFIX}/projects/{_seg(project_id)}/integrations/{_seg(provider)}",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(IntegrationOut, response)

    async def test_integration(
        self, project_id: str, provider: str, *, idempotency_key: str | None = None
    ) -> IntegrationTestOut:
        """``POST /projects/{id}/integrations/{provider}/test``."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/integrations/{_seg(provider)}/test",
            idempotency_key=idempotency_key,
        )
        return _decode(IntegrationTestOut, response)

    async def list_integrations(self, project_id: str) -> list[IntegrationOut]:
        """``GET /projects/{id}/integrations`` (secret references are never returned, only ``has_secret``)."""
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/integrations")
        return _decode_list(IntegrationOut, response)

    async def get_integration(self, project_id: str, provider: str) -> IntegrationOut:
        """``GET /projects/{id}/integrations/{provider}``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/projects/{_seg(project_id)}/integrations/{_seg(provider)}"
        )
        return _decode(IntegrationOut, response)

    async def delete_integration(self, project_id: str, provider: str) -> None:
        """``DELETE /projects/{id}/integrations/{provider}`` (project admin)."""
        await self._t.request("DELETE", f"{API_PREFIX}/projects/{_seg(project_id)}/integrations/{_seg(provider)}")

    async def publish_report(
        self,
        project_id: str,
        provider: str,
        body: IntegrationPublishRequest,
        *,
        idempotency_key: str | None = None,
    ) -> ApprovalOut:
        """``POST /projects/{id}/integrations/{provider}/publish`` → 202 pending publication approval.

        Publishes a terminal run's sanitized report (issue comment, GitHub check run or Slack message) only after a
        human approves; track it with :meth:`list_publications`.
        """
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/integrations/{_seg(provider)}/publish",
            json=_create_body(body),
            idempotency_key=key,
        )
        return _decode(ApprovalOut, response)

    async def list_publications(
        self, project_id: str, *, status: str | None = None, limit: int | None = None, cursor: str | None = None
    ) -> Page[PublicationOut]:
        """``GET /projects/{id}/publications?status=`` (outbound comments, check runs, messages, draft PRs)."""
        params = {**_page_params(limit, cursor), "status": status.upper() if status else None}
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/publications", params=params)
        return _decode_page(PublicationOut, response)

    async def get_publication(self, publication_id: str) -> PublicationOut:
        """``GET /publications/{id}``."""
        response = await self._t.request("GET", f"{API_PREFIX}/publications/{_seg(publication_id)}")
        return _decode(PublicationOut, response)

    async def deliver_webhook(
        self,
        provider: str,
        payload: bytes,
        *,
        headers: Mapping[str, str],
        content_type: str = "application/json",
        project_id: str | None = None,
    ) -> WebhookAck:
        """``POST /integrations/{provider}/webhooks?project_id=``: relay a provider webhook verbatim (signature
        headers included). Never retried: the provider owns redelivery."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/integrations/{_seg(provider)}/webhooks",
            params={"project_id": project_id},
            body=lambda: {"content": payload},
            headers={**headers, "Content-Type": content_type},
            retryable=False,
        )
        if not response.content:
            return WebhookAck(status="accepted")
        return _decode(WebhookAck, response)

    # ---------------------------------------------------------------------------------- operators / audit
    async def list_workers(self) -> list[WorkerOut]:
        """``GET /admin/workers``."""
        return _decode_list(WorkerOut, await self._t.request("GET", f"{API_PREFIX}/admin/workers"))

    async def list_worker_pools(self) -> list[WorkerPoolOut]:
        """``GET /worker-pools``."""
        return _decode_list(WorkerPoolOut, await self._t.request("GET", f"{API_PREFIX}/worker-pools"))

    async def get_worker_pool_health(self, pool_id: str) -> WorkerPoolOut:
        """``GET /worker-pools/{id}/health``."""
        response = await self._t.request("GET", f"{API_PREFIX}/worker-pools/{_seg(pool_id)}/health")
        return _decode(WorkerPoolOut, response)

    async def list_audit_events(
        self, project_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[AuditEventOut]:
        """``GET /projects/{id}/audit``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/projects/{_seg(project_id)}/audit", params=_page_params(limit, cursor)
        )
        return _decode_page(AuditEventOut, response)

    async def create_audit_export(
        self, project_id: str, body: AuditExportCreate | None = None, *, idempotency_key: str | None = None
    ) -> AuditExportOut:
        """``POST /projects/{id}/audit-exports``."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/audit-exports",
            json=_create_body(body or AuditExportCreate()),
            idempotency_key=idempotency_key,
        )
        return _decode(AuditExportOut, response)

    # ---------------------------------------------------------------------------------- capabilities / adapters
    async def get_capabilities(self) -> CapabilitiesOut:
        """``GET /capabilities``."""
        return _decode(CapabilitiesOut, await self._t.request("GET", f"{API_PREFIX}/capabilities"))

    async def list_adapters(self) -> list[AdapterOut]:
        """``GET /adapters``."""
        return _decode_list(AdapterOut, await self._t.request("GET", f"{API_PREFIX}/adapters"))

    async def validate_adapter(
        self,
        body: AdapterValidateRequest | AdapterManifest,
        *,
        project_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> AdapterValidationOut:
        """``POST /adapters/validate?project_id=``: validate a manifest and its distribution trust.

        Nothing is installed or executed. With ``project_id`` (project owner) an allow-listed but unpinned adapter
        yields HTTP 202 and an ``INSTALL_ADAPTER`` approval id that a human decides; without it the caller needs
        ``workers:admin``.
        """
        request = body if isinstance(body, AdapterValidateRequest) else AdapterValidateRequest(manifest=body)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/adapters/validate",
            params={"project_id": project_id},
            json=_create_body(request),
            idempotency_key=idempotency_key,
        )
        return _decode(AdapterValidationOut, response)

    # ---------------------------------------------------------------------------------- experiments / fixes / visual
    async def create_experiment(
        self,
        case_id: str,
        body: ExperimentCreate | None = None,
        *,
        kind: str | None = None,
        attempts: int | None = None,
        seeds: Sequence[int] | None = None,
        browsers: Sequence[str] | None = None,
        fault_profile: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        fault: FaultProfile | Mapping[str, Any] | None = None,
        variants: Sequence[str] | None = None,
        baseline_ref: str | None = None,
        variant_ref: str | None = None,
    ) -> ExperimentOut:
        """``POST /cases/{id}/experiments`` → 202 queued experiment (200 on an idempotent replay).

        Pass an ``ExperimentCreate`` or ``kind=`` (``flaky_repeat``, ``fault_injection``, ``cross_browser``,
        ``event_order``, ``differential``, ``version_variant``) with optional ``attempts``/``seeds``/``browsers``,
        the typed ``fault`` (:class:`~bugclone_domain.models.faults.FaultProfile`, or the legacy free-form
        ``fault_profile``), ``variants`` (``<service>=<pinned image>``) and the pinned ``baseline_ref`` /
        ``variant_ref`` revisions. The request is validated locally against the domain rules first.
        """
        if body is None:
            if not kind:
                raise ValidationFailedError("experiment kind is required")
            fields: dict[str, Any] = {
                "kind": kind,
                "attempts": attempts,
                "seeds": list(seeds) if seeds is not None else None,
                "browsers": list(browsers) if browsers is not None else None,
                "fault_profile": dict(fault_profile) if fault_profile is not None else None,
                "fault": dict(fault) if isinstance(fault, Mapping) else fault,
                "variants": list(variants) if variants is not None else None,
                "baseline_ref": baseline_ref,
                "variant_ref": variant_ref,
                "idempotency_key": idempotency_key or Transport.new_key(),
            }
            body = ExperimentCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/cases/{_seg(case_id)}/experiments", json=_create_body(body), idempotency_key=key
        )
        return _decode(ExperimentOut, response)

    async def list_experiments(
        self,
        case_id: str,
        *,
        status: RunStatus | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[ExperimentOut]:
        """``GET /cases/{id}/experiments?status=``."""
        params = {**_page_params(limit, cursor), "status": _enum_value(status)}
        response = await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}/experiments", params=params)
        return _decode_page(ExperimentOut, response)

    async def get_experiment(self, experiment_id: str) -> ExperimentOut:
        """``GET /experiments/{id}``: status and, once finished, the aggregated result (rates, CI, attempts)."""
        return _decode(ExperimentOut, await self._t.request("GET", f"{API_PREFIX}/experiments/{_seg(experiment_id)}"))

    async def cancel_experiment(self, experiment_id: str, *, idempotency_key: str | None = None) -> ExperimentOut:
        """``POST /experiments/{id}/cancel``."""
        response = await self._t.request(
            "POST", f"{API_PREFIX}/experiments/{_seg(experiment_id)}/cancel", idempotency_key=idempotency_key
        )
        return _decode(ExperimentOut, response)

    async def wait_for_experiment(
        self,
        experiment_id: str,
        *,
        timeout: float | None = None,  # noqa: ASYNC109 - polling helper bounds itself with a deadline
        poll_interval: float = 2.0,
    ) -> ExperimentOut:
        """Poll until the experiment is terminal; raises :class:`~bugclone_sdk.errors.WaitTimeout` after ``timeout``."""
        return await self._poll(
            "experiment",
            experiment_id,
            lambda: self.get_experiment(experiment_id),
            lambda experiment: is_run_terminal(experiment.status),
            lambda _: poll_interval,
            timeout,
        )

    async def get_visual_comparison(
        self,
        case_id: str,
        *,
        expected: str | None = None,
        actual: str | None = None,
        masks: Sequence[str | Sequence[float]] | None = None,
        threshold: int | None = None,
    ) -> VisualComparisonOut:
        """``GET /cases/{id}/visual-comparison``: pixel/DOM comparison of two case screenshots.

        ``expected``/``actual`` are artifact ids (default: the latest ``reference_screenshot`` and ``screenshot``);
        each mask is a normalized box ``(x0, y0, x1, y1)`` (or the string ``"x0,y0,x1,y1"``) excluded from the
        diff; ``threshold`` is the per-channel tolerance 0..255. The result never decides a verdict.
        """
        if threshold is not None and not 0 <= threshold <= 255:
            raise ValidationFailedError("threshold must be between 0 and 255")
        encoded: list[str] = []
        for mask in masks or ():
            if isinstance(mask, str):
                encoded.append(mask)
                continue
            box = list(mask)
            if len(box) != 4:
                raise ValidationFailedError("a mask is four numbers x0,y0,x1,y1")
            encoded.append(",".join(f"{float(v):g}" for v in box))
        params = {"expected": expected, "actual": actual, "mask": encoded or None, "threshold": threshold}
        response = await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}/visual-comparison", params=params)
        return _decode(VisualComparisonOut, response)

    async def get_visual_timeline(self, case_id: str) -> VisualTimelineOut:
        """``GET /cases/{id}/visual-timeline`` (FP-09): ``NOT_BUILT``, ``PENDING``, ``READY`` (with the timeline)
        or ``FAILED`` (with ``reason``). Images are served through the ``*artifact_id`` fields."""
        response = await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}/visual-timeline")
        return _decode(VisualTimelineOut, response)

    async def ground_visual(
        self,
        case_id: str,
        body: GroundingRequest | None = None,
        *,
        text: str | None = None,
        selector: str | None = None,
        frame_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> GroundingResultOut:
        """``POST /cases/{id}/visual-timeline/ground``: locate an expected ``text`` and/or a DOM ``selector``
        (optionally in one ``frame_id``). The result is evidence, never a verdict."""
        if body is None:
            fields = {"text": text, "selector": selector, "frame_id": frame_id}
            body = GroundingRequest.model_validate({k: v for k, v in fields.items() if v is not None})
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/cases/{_seg(case_id)}/visual-timeline/ground",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(GroundingResultOut, response)

    async def correct_visual_observation(
        self, case_id: str, body: ManualCorrectionCreate, *, idempotency_key: str | None = None
    ) -> VisualTimelineOut:
        """``POST /cases/{id}/visual-timeline/corrections``: a human correction of one visual observation
        (``confirm``, ``reject``, ``replace_text`` with ``text``, ``set_bbox`` with ``bbox``); returns the updated
        timeline. The author is the caller."""
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/cases/{_seg(case_id)}/visual-timeline/corrections",
            json=_create_body(body),
            idempotency_key=key,
        )
        return _decode(VisualTimelineOut, response)

    async def create_visual_overlays(
        self, case_id: str, body: OverlayRequest | None = None, *, idempotency_key: str | None = None
    ) -> OverlayOut:
        """``POST /cases/{id}/visual-timeline/overlays``: render overlays of frames (default: every frame) with
        masks, optionally after a new expected/actual comparison. Each overlay PNG is an artifact."""
        body, key = _with_key(body or OverlayRequest(), idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/cases/{_seg(case_id)}/visual-timeline/overlays",
            json=_create_body(body),
            idempotency_key=key,
        )
        return _decode(OverlayOut, response)

    async def create_fix_proposal(
        self,
        case_id: str,
        body: FixProposalCreate | str,
        *,
        max_context_files: int | None = None,
        idempotency_key: str | None = None,
    ) -> FixProposalRecord:
        """``POST /cases/{id}/fix-proposals`` → 202 queued proposal (``PENDING``); ``body`` may be a run id.

        The diff is generated by a worker, stored as an artifact and never applied; a draft pull request needs
        :meth:`request_fix_pull_request` and a human-approved ``CREATE_PULL_REQUEST`` approval.
        """
        if isinstance(body, str):
            fields: dict[str, Any] = {
                "run_id": body,
                "max_context_files": max_context_files,
                "idempotency_key": idempotency_key or Transport.new_key(),
            }
            body = FixProposalCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST", f"{API_PREFIX}/cases/{_seg(case_id)}/fix-proposals", json=_create_body(body), idempotency_key=key
        )
        return _decode(FixProposalRecord, response)

    async def list_fix_proposals(
        self, case_id: str, *, status: str | None = None, limit: int | None = None, cursor: str | None = None
    ) -> Page[FixProposalRecord]:
        """``GET /cases/{id}/fix-proposals?status=`` (``PENDING``, ``PROPOSED``, ``NEEDS_INPUT``, ``REJECTED``,
        ``FAILED``)."""
        params = {**_page_params(limit, cursor), "status": status.upper() if status else None}
        response = await self._t.request("GET", f"{API_PREFIX}/cases/{_seg(case_id)}/fix-proposals", params=params)
        return _decode_page(FixProposalRecord, response)

    async def get_fix_proposal(self, proposal_id: str) -> FixProposalRecord:
        """``GET /fix-proposals/{id}``."""
        response = await self._t.request("GET", f"{API_PREFIX}/fix-proposals/{_seg(proposal_id)}")
        return _decode(FixProposalRecord, response)

    async def reject_fix_proposal(self, proposal_id: str, *, idempotency_key: str | None = None) -> FixProposalRecord:
        """``POST /fix-proposals/{id}/reject`` (409 ``Conflict`` when already rejected)."""
        response = await self._t.request(
            "POST", f"{API_PREFIX}/fix-proposals/{_seg(proposal_id)}/reject", idempotency_key=idempotency_key
        )
        return _decode(FixProposalRecord, response)

    async def request_fix_pull_request(
        self,
        proposal_id: str,
        body: PullRequestCreate | None = None,
        *,
        repo: str | None = None,
        base: str | None = None,
        head_branch: str | None = None,
        title: str | None = None,
        idempotency_key: str | None = None,
    ) -> ApprovalOut:
        """``POST /fix-proposals/{id}/pull-request`` → 202 pending ``CREATE_PULL_REQUEST`` approval.

        Nothing is pushed or opened until a human approves; the draft pull request is then published by the
        integration worker.
        """
        if body is None:
            fields: dict[str, Any] = {
                "repo": repo,
                "base": base,
                "head_branch": head_branch,
                "title": title,
                "idempotency_key": idempotency_key or Transport.new_key(),
            }
            body = PullRequestCreate.model_validate({k: v for k, v in fields.items() if v is not None})
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/fix-proposals/{_seg(proposal_id)}/pull-request",
            json=_create_body(body),
            idempotency_key=key,
        )
        return _decode(ApprovalOut, response)

    async def wait_for_fix_proposal(
        self,
        proposal_id: str,
        *,
        timeout: float | None = None,  # noqa: ASYNC109 - polling helper bounds itself with a deadline
        poll_interval: float = 2.0,
    ) -> FixProposalRecord:
        """Poll until the proposal leaves ``PENDING``; raises :class:`~bugclone_sdk.errors.WaitTimeout`."""
        return await self._poll(
            "fix_proposal",
            proposal_id,
            lambda: self.get_fix_proposal(proposal_id),
            lambda proposal: proposal.status in FIX_PROPOSAL_FINAL,
            lambda _: poll_interval,
            timeout,
        )

    # ---------------------------------------------------------------------------------- discovery
    async def create_campaign(
        self, project_id: str, body: CampaignCreate | DiscoverySpec, *, idempotency_key: str | None = None
    ) -> CampaignOut:
        """``POST /projects/{id}/discovery/campaigns`` (spec validated; may wait for START_DISCOVERY approval)."""
        if isinstance(body, DiscoverySpec):
            body = CampaignCreate(spec=body, idempotency_key=idempotency_key or Transport.new_key())
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/discovery/campaigns",
            json=_create_body(body),
            idempotency_key=key,
        )
        return _decode(CampaignOut, response)

    async def list_campaigns(
        self,
        project_id: str,
        *,
        status: CampaignStatus | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[CampaignOut]:
        """``GET /projects/{id}/discovery/campaigns?status=``."""
        params = {**_page_params(limit, cursor), "status": _enum_value(status)}
        response = await self._t.request(
            "GET", f"{API_PREFIX}/projects/{_seg(project_id)}/discovery/campaigns", params=params
        )
        return _decode_page(CampaignOut, response)

    async def get_campaign(self, campaign_id: str) -> CampaignOut:
        """``GET /discovery/campaigns/{id}``."""
        response = await self._t.request("GET", f"{API_PREFIX}/discovery/campaigns/{_seg(campaign_id)}")
        return _decode(CampaignOut, response)

    async def _campaign_command(self, campaign_id: str, command: str, idempotency_key: str | None) -> CampaignOut:
        response = await self._t.request(
            "POST", f"{API_PREFIX}/discovery/campaigns/{_seg(campaign_id)}/{command}", idempotency_key=idempotency_key
        )
        return _decode(CampaignOut, response)

    async def pause_campaign(self, campaign_id: str, *, idempotency_key: str | None = None) -> CampaignOut:
        """``POST /discovery/campaigns/{id}/pause``."""
        return await self._campaign_command(campaign_id, "pause", idempotency_key)

    async def resume_campaign(self, campaign_id: str, *, idempotency_key: str | None = None) -> CampaignOut:
        """``POST /discovery/campaigns/{id}/resume``."""
        return await self._campaign_command(campaign_id, "resume", idempotency_key)

    async def cancel_campaign(self, campaign_id: str, *, idempotency_key: str | None = None) -> CampaignOut:
        """``POST /discovery/campaigns/{id}/cancel``."""
        return await self._campaign_command(campaign_id, "cancel", idempotency_key)

    async def get_campaign_coverage(self, campaign_id: str) -> CoverageOut:
        """``GET /discovery/campaigns/{id}/coverage``."""
        response = await self._t.request("GET", f"{API_PREFIX}/discovery/campaigns/{_seg(campaign_id)}/coverage")
        return _decode(CoverageOut, response)

    async def list_campaign_findings(
        self,
        campaign_id: str,
        *,
        status: FindingStatus | str | None = None,
        severity: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[FindingOut]:
        """``GET /discovery/campaigns/{id}/findings?status=&severity=`` (severity: low, medium, high, critical)."""
        params = {**_page_params(limit, cursor), "status": _enum_value(status), "severity": severity}
        response = await self._t.request(
            "GET", f"{API_PREFIX}/discovery/campaigns/{_seg(campaign_id)}/findings", params=params
        )
        return _decode_page(FindingOut, response)

    async def get_finding(self, finding_id: str) -> FindingOut:
        """``GET /discovery/findings/{id}``."""
        return _decode(FindingOut, await self._t.request("GET", f"{API_PREFIX}/discovery/findings/{_seg(finding_id)}"))

    async def review_finding(
        self, finding_id: str, body: FindingReview, *, idempotency_key: str | None = None
    ) -> FindingOut:
        """``POST /discovery/findings/{id}/review``."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/discovery/findings/{_seg(finding_id)}/review",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(FindingOut, response)

    async def reproduce_finding(
        self, finding_id: str, body: FindingReproduce | None = None, *, idempotency_key: str | None = None
    ) -> FindingReproduceOut:
        """``POST /discovery/findings/{id}/reproduce`` → 202 the hand-off handle (BD-17, ``FindingReproduceOut``).

        The API creates (or reuses: ``DEDUPLICATED``) one case per finding and submits the recorded action
        sequence as test plan ``plan_id``; the plan waits for a human ``LAUNCH_PLAN`` approval (``approval_id``,
        status ``WAITING_APPROVAL``) before a run is queued. ``finding`` is the finding after the hand-off. An
        API that still answers the bare ``FindingOut`` (before contracts 0.11) is normalized into the same
        shape (``status`` ``QUEUED``, ``finding`` set, ``plan_id``/``approval_id`` unknown). Findings that are not
        reproducible answer 409 ``Conflict``.
        """
        body = body or FindingReproduce(idempotency_key=idempotency_key or Transport.new_key())
        body, key = _with_key(body, idempotency_key)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/discovery/findings/{_seg(finding_id)}/reproduce",
            json=_create_body(body),
            idempotency_key=key,
        )
        payload = _json(response)
        if isinstance(payload, dict) and "finding_id" not in payload and "id" in payload:
            finding: FindingOut = _validate(FindingOut, payload, response)
            return FindingReproduceOut(finding_id=finding.id, case_id=finding.case_id, finding=finding)
        return _validate(FindingReproduceOut, payload, response)  # type: ignore[no-any-return]

    async def wait_for_campaign(
        self,
        campaign_id: str,
        *,
        timeout: float | None = None,  # noqa: ASYNC109 - polling helper bounds itself with anyio.fail_after
        poll_interval: float = 5.0,
    ) -> CampaignOut:
        """Poll until the campaign is terminal, paused or waiting for approval/input.

        Raises :class:`~bugclone_sdk.errors.WaitTimeout` (a ``TimeoutError``) after ``timeout`` seconds.
        """
        waiting = {CampaignStatus.PAUSED, CampaignStatus.WAITING_APPROVAL, CampaignStatus.WAITING_INPUT}
        return await self._poll(
            "campaign",
            campaign_id,
            lambda: self.get_campaign(campaign_id),
            lambda campaign: is_campaign_terminal(campaign.status) or campaign.status in waiting,
            lambda _: poll_interval,
            timeout,
        )

    async def list_invariants(
        self,
        project_id: str,
        *,
        review_status: InvariantReviewStatus | str | None = None,
        invariant_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[InvariantOut]:
        """``GET /projects/{id}/invariants?review_status=&invariant_id=``."""
        params = {
            **_page_params(limit, cursor),
            "review_status": _enum_value(review_status),
            "invariant_id": invariant_id,
        }
        response = await self._t.request("GET", f"{API_PREFIX}/projects/{_seg(project_id)}/invariants", params=params)
        return _decode_page(InvariantOut, response)

    async def create_invariant(
        self, project_id: str, body: InvariantCreate | InvariantSpec, *, idempotency_key: str | None = None
    ) -> InvariantOut:
        """``POST /projects/{id}/invariants`` (a new reviewed revision; running campaigns stay frozen)."""
        request = body if isinstance(body, InvariantCreate) else InvariantCreate(spec=body)
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/invariants",
            json=_create_body(request),
            idempotency_key=idempotency_key,
        )
        return _decode(InvariantOut, response)

    async def list_schedules(
        self, project_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[ScheduleOut]:
        """``GET /projects/{id}/discovery/schedules``."""
        response = await self._t.request(
            "GET", f"{API_PREFIX}/projects/{_seg(project_id)}/discovery/schedules", params=_page_params(limit, cursor)
        )
        return _decode_page(ScheduleOut, response)

    async def create_schedule(
        self, project_id: str, body: ScheduleCreate, *, idempotency_key: str | None = None
    ) -> ScheduleOut:
        """``POST /projects/{id}/discovery/schedules`` (approved scoped schedule)."""
        response = await self._t.request(
            "POST",
            f"{API_PREFIX}/projects/{_seg(project_id)}/discovery/schedules",
            json=_create_body(body),
            idempotency_key=idempotency_key,
        )
        return _decode(ScheduleOut, response)


__all__ = ["BugCloneAPIError", "BugCloneClient"]
