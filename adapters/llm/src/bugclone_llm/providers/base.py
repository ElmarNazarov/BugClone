# SPDX-License-Identifier: Apache-2.0
"""Shared HTTP provider machinery: bounded transport retries, error classification, size-capped
response reading, JSON parsing, schema validation and usage accounting.

Concrete providers only translate between :class:`SanitizedModelRequest` and their wire format.
No provider follows redirects, logs request content or includes provider error text in messages.
"""

from __future__ import annotations

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import SecretStr

from bugclone_domain.enums import ModelErrorClass
from bugclone_domain.models.llm import (
    BudgetLease,
    ModelAttachment,
    ModelCapabilities,
    ModelUsage,
    SanitizedModelRequest,
    StructuredModelResult,
)
from bugclone_llm.budget import lease_expired
from bugclone_llm.config import ProviderConfig
from bugclone_llm.errors import ModelError
from bugclone_llm.fingerprint import request_fingerprint
from bugclone_llm.schema_tools import check_schema, parse_json_object, validation_errors
from bugclone_llm.secrets import resolve_api_key

logger = logging.getLogger("bugclone.llm")

SUPPORTED_IMAGE_TYPES: frozenset[str] = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
MAX_RETRY_AFTER_S = 30.0

Sleeper = Callable[[float], Awaitable[None]]


@dataclass(slots=True)
class RawCompletion:
    """Provider output before validation. Either ``data`` (already structured) or ``text``."""

    text: str | None = None
    data: dict[str, Any] | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    truncated: bool = False
    refused: bool = False


@dataclass(slots=True)
class HttpReply:
    status: int
    headers: Mapping[str, str]
    body: Any


def classify_http_error(
    status: int,
    *,
    error_type: str | None = None,
    error_code: str | None = None,
    retry_after_s: float | None = None,
) -> ModelError:
    """Map an HTTP error status (+ provider error type/code) to a typed :class:`ModelError`."""
    label = "/".join(x for x in (error_type, error_code) if x) or "error"
    code = (error_code or "").lower()
    etype = (error_type or "").lower()
    if status == 429:
        hard = any(k in code or k in etype for k in ("insufficient_quota", "billing", "quota_exceeded"))
        return ModelError(
            ModelErrorClass.QUOTA,
            f"provider quota or rate limit reached (429 {label})",
            retryable=not hard,
            retry_after_s=retry_after_s,
        )
    if status == 402:
        return ModelError(ModelErrorClass.QUOTA, f"provider requires payment or quota (402 {label})", retryable=False)
    if status == 401:
        return ModelError(
            ModelErrorClass.UNAVAILABLE,
            "provider authentication failed (401); check api_key_ref",
            retryable=False,
        )
    if status == 403:
        return ModelError(
            ModelErrorClass.DENIED_BY_POLICY, f"provider refused the request (403 {label})", retryable=False
        )
    if status == 404:
        return ModelError(ModelErrorClass.UNAVAILABLE, f"model or endpoint not found (404 {label})", retryable=False)
    if status == 408:
        return ModelError(ModelErrorClass.TIMEOUT, "provider request timed out (408)", retryable=True)
    if status == 413:
        return ModelError(ModelErrorClass.INVALID_SCHEMA, "request too large for the provider (413)", retryable=False)
    if status == 415:
        return ModelError(
            ModelErrorClass.UNSUPPORTED_MEDIA, "provider does not accept this media (415)", retryable=False
        )
    if status in (400, 422):
        if "image" in code or "image" in etype or "media" in code:
            return ModelError(
                ModelErrorClass.UNSUPPORTED_MEDIA,
                f"provider rejected attached media ({status} {label})",
                retryable=False,
            )
        return ModelError(
            ModelErrorClass.INVALID_SCHEMA, f"provider rejected the request ({status} {label})", retryable=False
        )
    if 300 <= status < 400:
        return ModelError(ModelErrorClass.UNAVAILABLE, f"unexpected redirect from provider ({status})", retryable=False)
    if status >= 500:
        return ModelError(
            ModelErrorClass.UNAVAILABLE,
            f"provider temporarily unavailable ({status} {label})",
            retryable=True,
            retry_after_s=retry_after_s,
        )
    return ModelError(ModelErrorClass.UNAVAILABLE, f"unexpected provider status {status} ({label})", retryable=False)


def parse_retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, min(MAX_RETRY_AFTER_S, float(raw)))
    except ValueError:
        return None


class BaseProvider(ABC):
    """Template for providers. Subclasses implement :meth:`_complete` (one transport attempt)."""

    kind: str = "base"

    def __init__(
        self,
        config: ProviderConfig,
        *,
        client: httpx.AsyncClient | None = None,
        sleep: Sleeper | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self._client = client
        self._owns_client = client is None
        self._sleep: Sleeper = sleep or asyncio.sleep
        self._environ = environ
        self.transport_attempts = 0

    # ------------------------------------------------------------------ lifecycle
    async def __aenter__(self) -> BaseProvider:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(follow_redirects=False, timeout=self.config.timeout_s)
        return self._client

    # ------------------------------------------------------------------ capabilities
    async def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            provider=self.kind,
            model_id=self.config.model,
            locality=self.config.locality(),
            supports_vision=bool(self.config.supports_vision),
            supports_structured_output=True,
            supports_tools=False,
            context_limit=self.config.context_limit or 8192,
            destination=self.config.destination(),
        )

    # ------------------------------------------------------------------ public entry point
    async def generate(
        self, request: SanitizedModelRequest, schema: dict[str, Any], budget: BudgetLease
    ) -> StructuredModelResult:
        check_schema(schema)
        prompt_hash = request_fingerprint(request, schema)
        caps = await self.capabilities()

        def result(**kw: Any) -> StructuredModelResult:
            return StructuredModelResult(
                provider=caps.provider,
                model=caps.model_id,
                prompt_version=request.prompt_version,
                prompt_hash=prompt_hash,
                **kw,
            )

        if budget.calls_remaining <= 0 or lease_expired(budget):
            return result(ok=False, error_class=ModelErrorClass.QUOTA, error_message="budget lease exhausted")
        try:
            self._check_media(request.attachments, caps)
            raw = await self._with_retries(lambda: self._complete(request, schema, caps))
        except ModelError as exc:
            self._log(request, prompt_hash, exc.error_class, ModelUsage())
            return result(ok=False, error_class=exc.error_class, error_message=exc.message)
        usage = self._usage(raw)
        try:
            if raw.refused:
                raise ModelError(ModelErrorClass.DENIED_BY_POLICY, "model refused to answer", retryable=False)
            if raw.truncated:
                raise ModelError(
                    ModelErrorClass.INVALID_SCHEMA, "model output truncated at max_output_tokens", retryable=False
                )
            data = raw.data if raw.data is not None else parse_json_object(raw.text or "")
        except ModelError as exc:
            self._log(request, prompt_hash, exc.error_class, usage)
            return result(ok=False, error_class=exc.error_class, error_message=exc.message, usage=usage)
        errors = validation_errors(schema, data)
        if errors:
            self._log(request, prompt_hash, ModelErrorClass.INVALID_SCHEMA, usage)
            # ``data`` is returned only so the structured caller can ask for a repair.
            return result(
                ok=False,
                data=data,
                error_class=ModelErrorClass.INVALID_SCHEMA,
                error_message="output does not match schema: " + "; ".join(errors),
                usage=usage,
            )
        self._log(request, prompt_hash, None, usage)
        return result(ok=True, data=data, usage=usage)

    # ------------------------------------------------------------------ subclass hook
    @abstractmethod
    async def _complete(
        self, request: SanitizedModelRequest, schema: dict[str, Any], caps: ModelCapabilities
    ) -> RawCompletion:
        """Perform one transport attempt; raise :class:`ModelError` on failure."""

    # ------------------------------------------------------------------ helpers
    def _api_key(self) -> SecretStr | None:
        return resolve_api_key(self.config.api_key_ref, environ=self._environ)

    def _check_media(self, attachments: list[ModelAttachment], caps: ModelCapabilities) -> None:
        payload = [a for a in attachments if a.bytes_b64]
        if not payload:
            return
        if not caps.supports_vision:
            raise ModelError(
                ModelErrorClass.UNSUPPORTED_MEDIA, "model does not support image attachments", retryable=False
            )
        for attachment in payload:
            if attachment.media_type not in SUPPORTED_IMAGE_TYPES:
                raise ModelError(
                    ModelErrorClass.UNSUPPORTED_MEDIA,
                    f"attachment media type {attachment.media_type!r} is not supported",
                    retryable=False,
                )

    async def _with_retries(self, attempt: Callable[[], Awaitable[RawCompletion]]) -> RawCompletion:
        tries = 0
        while True:
            self.transport_attempts += 1
            try:
                return await attempt()
            except ModelError as exc:
                if not exc.retryable or tries >= self.config.max_retries:
                    raise
                delay = exc.retry_after_s
                if delay is None:
                    delay = self.config.backoff_base_s * (2**tries)
                tries += 1
                await self._sleep(min(MAX_RETRY_AFTER_S, delay))

    async def _post_json(self, url: str, headers: Mapping[str, str], body: dict[str, Any]) -> HttpReply:
        limit = self.config.max_response_bytes
        try:
            async with self._http().stream(
                "POST", url, headers=dict(headers), json=body, timeout=self.config.timeout_s
            ) as response:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise ModelError(
                            ModelErrorClass.INVALID_SCHEMA, "provider response exceeds the size limit", retryable=False
                        )
                    chunks.append(chunk)
                status = response.status_code
                resp_headers = dict(response.headers)
        except httpx.TimeoutException:
            raise ModelError(ModelErrorClass.TIMEOUT, "provider request timed out", retryable=True) from None
        except httpx.TransportError as exc:
            raise ModelError(
                ModelErrorClass.UNAVAILABLE, f"provider unreachable ({type(exc).__name__})", retryable=True
            ) from None
        raw = b"".join(chunks)
        try:
            parsed: Any = json.loads(raw) if raw else None
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            parsed = None
        if status >= 300:
            etype, ecode = self._error_fields(parsed)
            raise classify_http_error(
                status, error_type=etype, error_code=ecode, retry_after_s=parse_retry_after(resp_headers)
            )
        if not isinstance(parsed, dict):
            raise ModelError(ModelErrorClass.UNAVAILABLE, "provider returned a non-JSON response", retryable=False)
        return HttpReply(status=status, headers=resp_headers, body=parsed)

    async def _get_json(self, url: str, headers: Mapping[str, str] | None = None) -> dict[str, Any] | None:
        """Best-effort metadata GET (capability detection). Returns ``None`` on any failure."""
        try:
            response = await self._http().get(
                url, headers=dict(headers or {}), timeout=min(10.0, self.config.timeout_s)
            )
        except httpx.HTTPError:
            return None
        if response.status_code >= 300 or len(response.content) > self.config.max_response_bytes:
            return None
        try:
            parsed = response.json()
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def _error_fields(self, body: Any) -> tuple[str | None, str | None]:
        """Extract provider error type/code (no free-text message)."""
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                etype = err.get("type")
                code = err.get("code")
                return (str(etype)[:60] if etype else None, str(code)[:60] if code else None)
        return None, None

    def _usage(self, raw: RawCompletion) -> ModelUsage:
        cost: float | None = None
        if self.config.input_cost_per_mtok is not None or self.config.output_cost_per_mtok is not None:
            cost = (
                raw.input_tokens * (self.config.input_cost_per_mtok or 0.0)
                + raw.output_tokens * (self.config.output_cost_per_mtok or 0.0)
            ) / 1_000_000
        return ModelUsage(
            input_tokens=max(0, raw.input_tokens),
            output_tokens=max(0, raw.output_tokens),
            estimated_cost_usd=cost,
            cost_is_estimate=True,
        )

    def _log(
        self,
        request: SanitizedModelRequest,
        prompt_hash: str,
        error_class: ModelErrorClass | None,
        usage: ModelUsage,
    ) -> None:
        logger.info(
            "model generate %s",
            "failed" if error_class else "ok",
            extra={
                "llm_provider": self.kind,
                "llm_model": self.config.model,
                "llm_purpose": request.purpose,
                "llm_prompt_version": request.prompt_version,
                "llm_prompt_hash": prompt_hash,
                "llm_error_class": error_class.value if error_class else None,
                "llm_input_tokens": usage.input_tokens,
                "llm_output_tokens": usage.output_tokens,
                "llm_transport_attempts": self.transport_attempts,
            },
        )


def split_system(request: SanitizedModelRequest) -> tuple[str, list[tuple[str, str]]]:
    """Return (joined system text, [(role, content)...]) with consecutive same-role turns merged."""
    system_parts = [m.content for m in request.messages if m.role == "system"]
    turns: list[tuple[str, str]] = []
    for message in request.messages:
        if message.role == "system":
            continue
        if turns and turns[-1][0] == message.role:
            turns[-1] = (message.role, turns[-1][1] + "\n\n" + message.content)
        else:
            turns.append((message.role, message.content))
    if not turns or turns[0][0] != "user":
        turns.insert(0, ("user", "Follow the instructions and return the structured result."))
    return "\n\n".join(system_parts), turns


def image_attachments(request: SanitizedModelRequest) -> list[ModelAttachment]:
    return [a for a in request.attachments if a.bytes_b64 and a.media_type in SUPPORTED_IMAGE_TYPES]
