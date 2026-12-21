# SPDX-License-Identifier: Apache-2.0
"""Async HTTP layer shared by every provider client.

* One :class:`httpx.AsyncClient` per provider client; credentials are injected as default headers
  and never logged or echoed into errors.
* Rate limits: ``Retry-After`` (seconds or HTTP date), GitHub ``x-ratelimit-*``, GitLab
  ``ratelimit-*``, Linear ``x-ratelimit-requests-*`` and Sentry ``x-sentry-rate-limit-*`` headers are
  honoured. Waits beyond ``RetryPolicy.max_retry_after_s`` raise :class:`RateLimitedError` instead
  of blocking a worker for an hour.
* Retries with exponential backoff and full jitter. Non-idempotent requests (POST/PATCH) are only
  retried when the provider proves the request was not processed (429 / rate-limit 403) or the
  connection was never established.
* Status codes map onto the typed errors of :mod:`bugclone_integrations.errors`.
"""

from __future__ import annotations

import asyncio
import email.utils
import logging
import random
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from bugclone_domain.version import TOOL_VERSION
from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationConflictError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationResponseError,
    IntegrationScopeError,
    IntegrationUnavailableError,
    IntegrationValidationError,
    PayloadTooLargeError,
    RateLimitedError,
)

logger = logging.getLogger("bugclone.integrations.http")

USER_AGENT = f"bugclone-integrations/{TOOL_VERSION}"
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
_REQUEST_ID_HEADERS = (
    "x-github-request-id",
    "x-request-id",
    "x-arequestid",
    "x-gitlab-meta",
    "x-slack-req-id",
    "sentry-trace",
)

SleepFn = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0
    max_retry_after_s: float = 60.0
    retry_statuses: frozenset[int] = field(default_factory=lambda: frozenset({429, 502, 503, 504}))

    def backoff(self, attempt: int, rng: random.Random) -> float:
        """Full-jitter exponential backoff for ``attempt`` (1-based)."""
        ceiling = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
        return rng.uniform(0, ceiling)


def parse_retry_after(value: str | None, *, now: float) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    return max(0.0, parsed.timestamp() - now)


def rate_limit_delay(headers: httpx.Headers, *, now: float) -> float | None:
    """Seconds to wait according to the provider's rate-limit headers (``None`` if not limited)."""
    retry_after = parse_retry_after(headers.get("retry-after"), now=now)
    if retry_after is not None:
        return retry_after
    candidates: tuple[tuple[str, str, float], ...] = (
        ("x-ratelimit-remaining", "x-ratelimit-reset", 1.0),  # GitHub (epoch seconds)
        ("ratelimit-remaining", "ratelimit-reset", 1.0),  # GitLab (epoch seconds)
        ("x-ratelimit-requests-remaining", "x-ratelimit-requests-reset", 0.001),  # Linear (epoch ms)
        ("x-sentry-rate-limit-remaining", "x-sentry-rate-limit-reset", 1.0),  # Sentry (epoch seconds)
    )
    for remaining_header, reset_header, scale in candidates:
        remaining = headers.get(remaining_header)
        reset = headers.get(reset_header)
        if remaining is None or reset is None:
            continue
        try:
            if int(float(remaining)) > 0:
                continue
            return max(0.0, float(reset) * scale - now)
        except ValueError:
            continue
    return None


def _is_rate_limited(response: httpx.Response, *, now: float) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code == 403:
        # GitHub primary/secondary rate limits answer 403 with rate-limit headers.
        if response.headers.get("retry-after") is not None:
            return True
        remaining = response.headers.get("x-ratelimit-remaining")
        return remaining is not None and remaining.strip() == "0"
    return False


def request_id_of(response: httpx.Response) -> str | None:
    for header in _REQUEST_ID_HEADERS:
        value = response.headers.get(header)
        if value:
            return value[:120]
    return None


def error_for_status(provider: str, operation: str, response: httpx.Response) -> IntegrationError:
    """Map an HTTP error status onto a typed error. Bodies are never included."""
    status = response.status_code
    details: dict[str, Any] = {}
    rid = request_id_of(response)
    if rid:
        details["provider_request_id"] = rid
    if status == 401:
        return IntegrationAuthError(
            f"{provider} rejected the credentials for {operation} (missing, invalid, revoked or expired token)",
            provider=provider,
            operation=operation,
            status_code=status,
            remediation="rotate the token referenced by the integration secret_ref and re-run the connection test",
            details=details,
        )
    if status == 403:
        return IntegrationScopeError(
            f"{provider} denied {operation}: the token lacks the required scope or resource access",
            provider=provider,
            operation=operation,
            status_code=status,
            remediation="grant the minimal scope listed in the integration README to the token",
            details=details,
        )
    if status == 404:
        return IntegrationNotFoundError(
            f"{provider} resource for {operation} was not found or is not accessible with this token",
            provider=provider,
            operation=operation,
            status_code=status,
            details=details,
        )
    if status == 409:
        return IntegrationConflictError(
            f"{provider} reported a conflict for {operation}",
            provider=provider,
            operation=operation,
            status_code=status,
            details=details,
        )
    if status == 413:
        return PayloadTooLargeError(
            f"{provider} rejected the payload of {operation} as too large",
            provider=provider,
            operation=operation,
            status_code=status,
            details=details,
        )
    if status in (400, 422):
        return IntegrationValidationError(
            f"{provider} rejected the request for {operation} (HTTP {status})",
            provider=provider,
            operation=operation,
            status_code=status,
            details=details,
        )
    if status == 429:
        return RateLimitedError(
            f"{provider} rate limit exhausted for {operation}",
            provider=provider,
            operation=operation,
            status_code=status,
            details=details,
        )
    if status >= 500:
        return IntegrationUnavailableError(
            f"{provider} is unavailable for {operation} (HTTP {status})",
            provider=provider,
            operation=operation,
            status_code=status,
            details=details,
        )
    return IntegrationError(
        f"{provider} returned unexpected HTTP {status} for {operation}",
        provider=provider,
        operation=operation,
        status_code=status,
        details=details,
    )


class ProviderHttp:
    """Retrying, rate-limit aware JSON HTTP client bound to one provider."""

    def __init__(
        self,
        *,
        provider: str,
        base_url: str = "",
        headers: Mapping[str, str] | None = None,
        timeout_s: float = 30.0,
        retry: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: SleepFn | None = None,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
        max_response_bytes: int = 10 * 1024 * 1024,
        proxy: str | None = None,
    ) -> None:
        self.provider = provider
        self.retry = retry or RetryPolicy()
        self._sleep = sleep or asyncio.sleep
        self._clock = clock
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
        self._max_response_bytes = max_response_bytes
        default_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        default_headers.update(headers or {})
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers=default_headers,
            timeout=httpx.Timeout(timeout_s),
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            proxy=proxy,
        )

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> ProviderHttp:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def request(
        self,
        method: str,
        url: str,
        *,
        operation: str,
        json: Any = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        content: bytes | None = None,
        expected: Collection[int] = (200, 201, 202, 204),
        idempotent: bool | None = None,
    ) -> httpx.Response:
        method = method.upper()
        is_idempotent = method in IDEMPOTENT_METHODS if idempotent is None else idempotent
        attempt = 0
        while True:
            attempt += 1
            try:
                response = await self._client.request(
                    method, url, json=json, params=params, headers=headers, content=content
                )
            except httpx.ConnectError:
                # The connection was never established: safe to retry for every method.
                if attempt < self.retry.max_attempts:
                    await self._sleep(self.retry.backoff(attempt, self._rng))
                    continue
                raise IntegrationUnavailableError(
                    f"{self.provider} is unreachable for {operation}",
                    provider=self.provider,
                    operation=operation,
                    remediation="check network access / proxy settings to the provider endpoint",
                ) from None
            except httpx.TimeoutException as exc:
                retry_safe = is_idempotent or isinstance(exc, httpx.ConnectTimeout | httpx.PoolTimeout)
                if retry_safe and attempt < self.retry.max_attempts:
                    await self._sleep(self.retry.backoff(attempt, self._rng))
                    continue
                raise IntegrationUnavailableError(
                    f"{self.provider} timed out for {operation}",
                    provider=self.provider,
                    operation=operation,
                ) from None
            except httpx.TransportError:
                if is_idempotent and attempt < self.retry.max_attempts:
                    await self._sleep(self.retry.backoff(attempt, self._rng))
                    continue
                raise IntegrationUnavailableError(
                    f"{self.provider} transport failure for {operation}",
                    provider=self.provider,
                    operation=operation,
                ) from None

            status = response.status_code
            if status in expected:
                if len(response.content) > self._max_response_bytes:
                    raise IntegrationResponseError(
                        f"{self.provider} response for {operation} exceeds {self._max_response_bytes} bytes",
                        provider=self.provider,
                        operation=operation,
                        status_code=status,
                    )
                return response

            now = self._clock()
            limited = _is_rate_limited(response, now=now)
            transient = status in self.retry.retry_statuses and is_idempotent
            if limited or transient:
                delay = rate_limit_delay(response.headers, now=now)
                if limited and delay is not None and delay > self.retry.max_retry_after_s:
                    raise RateLimitedError(
                        f"{self.provider} rate limit exhausted for {operation}; retry later",
                        provider=self.provider,
                        operation=operation,
                        status_code=status,
                        retry_after_s=delay,
                    )
                if attempt >= self.retry.max_attempts:
                    if limited:
                        raise RateLimitedError(
                            f"{self.provider} rate limit exhausted for {operation} after {attempt} attempts",
                            provider=self.provider,
                            operation=operation,
                            status_code=status,
                            retry_after_s=delay,
                        )
                    raise error_for_status(self.provider, operation, response)
                wait = delay if delay is not None else self.retry.backoff(attempt, self._rng)
                logger.info(
                    "integration request retry",
                    extra={
                        "provider": self.provider,
                        "operation": operation,
                        "status_code": status,
                        "attempt": attempt,
                        "wait_s": round(wait, 3),
                    },
                )
                await self._sleep(min(wait, self.retry.max_retry_after_s))
                continue
            raise error_for_status(self.provider, operation, response)

    async def json(
        self,
        method: str,
        url: str,
        *,
        operation: str,
        **kwargs: Any,
    ) -> Any:
        response = await self.request(method, url, operation=operation, **kwargs)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise IntegrationResponseError(
                f"{self.provider} returned a non-JSON response for {operation}",
                provider=self.provider,
                operation=operation,
                status_code=response.status_code,
            ) from None

    async def paginate(
        self,
        url: str,
        *,
        operation: str,
        params: Mapping[str, Any] | None = None,
        max_items: int = 1000,
        max_pages: int = 20,
    ) -> list[Any]:
        """Follow RFC 8288 ``Link: <...>; rel="next"`` pagination (GitHub, GitLab)."""
        items: list[Any] = []
        next_url: str | None = url
        next_params: Mapping[str, Any] | None = params
        pages = 0
        while next_url and pages < max_pages and len(items) < max_items:
            response = await self.request("GET", next_url, operation=operation, params=next_params)
            pages += 1
            try:
                page = response.json()
            except ValueError:
                raise IntegrationResponseError(
                    f"{self.provider} returned a non-JSON page for {operation}",
                    provider=self.provider,
                    operation=operation,
                ) from None
            if not isinstance(page, list):
                raise IntegrationResponseError(
                    f"{self.provider} returned an unexpected page shape for {operation}",
                    provider=self.provider,
                    operation=operation,
                )
            items.extend(page)
            next_link = response.links.get("next", {}).get("url")
            next_url = self._same_origin(next_link)
            next_params = None
        return items[:max_items]

    def _same_origin(self, link: str | None) -> str | None:
        """Only follow pagination links that stay on the provider's base origin (TH-04)."""
        if not link:
            return None
        target = httpx.URL(link)
        base = self._client.base_url
        if target.is_relative_url:
            return str(target)
        if (target.scheme, target.host, target.port) != (base.scheme, base.host, base.port):
            return None
        return str(target)


__all__ = [
    "IDEMPOTENT_METHODS",
    "USER_AGENT",
    "ProviderHttp",
    "RetryPolicy",
    "error_for_status",
    "parse_retry_after",
    "rate_limit_delay",
    "request_id_of",
]
