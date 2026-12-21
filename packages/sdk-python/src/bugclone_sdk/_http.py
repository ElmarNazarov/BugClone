# SPDX-License-Identifier: Apache-2.0
"""HTTP transport: auth headers, request ids, idempotency keys, bounded retries with backoff."""

from __future__ import annotations

import os
import random
import ssl
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from anyio import sleep as _sleep

from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.version import TOOL_VERSION
from bugclone_sdk.errors import BudgetExhausted, BugCloneAPIError, ConnectionFailed, error_from_response

USER_AGENT = f"bugclone-sdk-python/{TOOL_VERSION}"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
IDEMPOTENT_METHODS = SAFE_METHODS | {"PUT", "DELETE"}
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Failures where the request certainly did not reach the server: always safe to retry.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
#: Failures where the server may have processed the request: retry only idempotent requests.
_AMBIGUOUS = (httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)


def tls_context(verify: bool | str = True) -> ssl.SSLContext:
    """A TLS context that always validates certificates and host names (FR-47).

    ``True`` uses httpx's default trust store (``SSL_CERT_FILE``/``SSL_CERT_DIR`` or certifi); a string
    is a CA bundle file or directory for private CAs. Validation cannot be turned off.
    """
    if verify is False:
        raise ValidationFailedError("TLS certificate validation cannot be disabled; pass a CA bundle path")
    if verify is True:
        context = httpx.create_ssl_context()
    elif isinstance(verify, str) and os.path.isdir(verify):
        context = ssl.create_default_context(capath=verify)
    elif isinstance(verify, str) and os.path.isfile(verify):
        context = ssl.create_default_context(cafile=verify)
    else:
        raise ValidationFailedError("verify must be True or the path of a CA bundle file or directory")
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with jitter. Non-idempotent requests are never retried silently (§10.3)."""

    max_retries: int = 3
    backoff_base: float = 0.25
    backoff_max: float = 8.0
    jitter: bool = True
    retry_statuses: frozenset[int] = field(default_factory=lambda: frozenset({429, 502, 503, 504}))
    #: Statuses meaning the server declined *before* processing: retried even for non-idempotent calls.
    declined_statuses: frozenset[int] = field(default_factory=lambda: frozenset({429, 503}))

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return min(retry_after, self.backoff_max)
        cap = min(self.backoff_max, self.backoff_base * (2**attempt))
        if not self.jitter:
            return cap
        return cap / 2 + random.uniform(0, cap / 2)  # noqa: S311 - jitter, not cryptography


NO_RETRY = RetryPolicy(max_retries=0)

BodyFactory = Callable[[], dict[str, Any]]


class Transport:
    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        timeout: httpx.Timeout | float,
        retry: RetryPolicy,
        verify: bool | str,
        http_client: httpx.AsyncClient | None = None,
        user_agent: str | None = None,
    ) -> None:
        self.base_url = base_url
        self._token = token
        self.retry = retry
        headers = {"User-Agent": user_agent or USER_AGENT, "Accept": "application/json"}
        self._owns_client = http_client is None
        self.client = http_client or httpx.AsyncClient(timeout=timeout, verify=tls_context(verify), headers=headers)
        self._default_headers = headers

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def url(self, path: str) -> str:
        return self.base_url + path

    def _headers(
        self, method: str, extra: Mapping[str, str] | None, idempotency_key: str | None, request_id: str
    ) -> dict[str, str]:
        headers = dict(self._default_headers)
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        headers["X-Request-ID"] = request_id
        if idempotency_key is not None and method in MUTATING_METHODS:
            headers["Idempotency-Key"] = idempotency_key
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def new_key() -> str:
        return str(uuid.uuid4())

    def _is_idempotent(self, method: str, idempotency_key: str | None, retryable: bool | None) -> bool:
        if retryable is not None:
            return retryable
        return method in IDEMPOTENT_METHODS or idempotency_key is not None

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        body: BodyFactory | None = None,
        headers: Mapping[str, str] | None = None,
        idempotency_key: str | None = None,
        retryable: bool | None = None,
        ok_statuses: frozenset[int] | None = None,
        absolute_url: str | None = None,
    ) -> httpx.Response:
        """Send a request; return the response for 2xx (or ``ok_statuses``), else raise a typed error."""
        method = method.upper()
        if method in MUTATING_METHODS and idempotency_key is None:
            idempotency_key = self.new_key()
        idempotent = self._is_idempotent(method, idempotency_key, retryable)
        request_id = str(uuid.uuid4())
        clean_params = {k: _param(v) for k, v in (params or {}).items() if v is not None}
        attempt = 0
        while True:
            req_headers = self._headers(method, headers, idempotency_key, request_id)
            kwargs: dict[str, Any] = body() if body is not None else {}
            if json is not None:
                kwargs["json"] = json
            try:
                response = await self.client.request(
                    method, absolute_url or self.url(path), params=clean_params or None, headers=req_headers, **kwargs
                )
            except _NOT_SENT as exc:
                if attempt < self.retry.max_retries:
                    await _sleep(self.retry.delay(attempt))
                    attempt += 1
                    continue
                raise ConnectionFailed(
                    f"cannot reach the BugClone API ({type(exc).__name__})", request_id=request_id
                ) from exc
            except _AMBIGUOUS as exc:
                if idempotent and attempt < self.retry.max_retries:
                    await _sleep(self.retry.delay(attempt))
                    attempt += 1
                    continue
                raise ConnectionFailed(
                    f"connection to the BugClone API failed ({type(exc).__name__})", request_id=request_id
                ) from exc
            if response.is_success or (ok_statuses and response.status_code in ok_statuses):
                return response
            error = error_from_response(response)
            if error.request_id is None:
                error.request_id = request_id
            transient = not isinstance(error, BudgetExhausted)  # an exhausted budget does not recover by waiting
            if transient and self._should_retry(response.status_code, idempotent) and attempt < self.retry.max_retries:
                await _sleep(self.retry.delay(attempt, error.retry_after))
                attempt += 1
                continue
            raise error

    def _should_retry(self, status: int, idempotent: bool) -> bool:
        if status not in self.retry.retry_statuses:
            return False
        return idempotent or status in self.retry.declined_statuses

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        absolute_url: str | None = None,
        stream_timeout: httpx.Timeout | None = None,
    ) -> AsyncIterator[httpx.Response]:
        """Open a streaming response (no automatic retries; callers handle resume)."""
        request_id = str(uuid.uuid4())
        req_headers = self._headers(method.upper(), headers, None, request_id)
        clean_params = {k: _param(v) for k, v in (params or {}).items() if v is not None}
        extra: dict[str, Any] = {"timeout": stream_timeout} if stream_timeout is not None else {}
        try:
            async with self.client.stream(
                method.upper(),
                absolute_url or self.url(path),
                params=clean_params or None,
                headers=req_headers,
                **extra,
            ) as response:
                if not response.is_success:
                    await response.aread()
                    error = error_from_response(response)
                    if error.request_id is None:
                        error.request_id = request_id
                    raise error
                yield response
        except _NOT_SENT as exc:
            raise ConnectionFailed(
                f"cannot reach the BugClone API ({type(exc).__name__})", request_id=request_id
            ) from exc


def _param(value: Any) -> Any:
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


__all__ = ["NO_RETRY", "BugCloneAPIError", "RetryPolicy", "Transport"]
