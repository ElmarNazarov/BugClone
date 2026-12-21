# SPDX-License-Identifier: Apache-2.0
"""Common base for provider clients: construction from ``IntegrationConfig``, secret handling,
approval-gated attachment download and the ``deliver`` contract used by the Publisher."""

from __future__ import annotations

import hashlib
import ipaddress
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar, Self
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from bugclone_domain.models.api import IntegrationConfig, IntegrationTestOut
from bugclone_integrations.approvals import ApprovalLike, validate_attachment_approval
from bugclone_integrations.errors import (
    IntegrationPolicyError,
    IntegrationUnavailableError,
    IntegrationValidationError,
    PayloadTooLargeError,
    UnsupportedOperationError,
)
from bugclone_integrations.http import USER_AGENT, ProviderHttp, RetryPolicy, SleepFn, error_for_status
from bugclone_integrations.importing import LinkPolicy
from bugclone_integrations.models import DeliveryResult, EvidenceLink, FetchedAttachment
from bugclone_integrations.publisher import PublishAuthorization, PublishPayload, require_authorization
from bugclone_integrations.redaction import DefaultRedactor, Redactor
from bugclone_integrations.secrets import DefaultSecretResolver, Secret, SecretResolver

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_REDIRECTS = 5
_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-]+")


def parse_settings[T: BaseModel](model: type[T], settings: Mapping[str, Any], *, provider: str) -> T:
    try:
        return model.model_validate(dict(settings))
    except ValidationError as exc:
        # Messages only (never ``input``): a misconfigured value may be a pasted credential.
        errors = exc.errors(include_input=False, include_url=False)
        fields = sorted({".".join(str(p) for p in err["loc"]) or "settings" for err in errors})
        problems = [f"{'.'.join(str(p) for p in err['loc']) or 'settings'}: {err['msg']}" for err in errors]
        raise IntegrationValidationError(
            f"invalid {provider} integration settings: {'; '.join(problems)[:500]}",
            provider=provider,
            operation="configure",
            details={"fields": fields, "problems": problems[:20]},
        ) from None


def _is_private_literal(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local or address.is_reserved


class ProviderClient:
    """Base class. Subclasses set ``provider``/``settings_model`` and implement ``_build``."""

    provider: ClassVar[str] = "integration"
    settings_model: ClassVar[type[BaseModel]]
    requires_secret: ClassVar[bool] = True

    def __init__(
        self,
        *,
        project_id: str,
        settings: Any,
        http: ProviderHttp,
        auth_headers: Mapping[str, str] | None = None,
        redactor: Redactor | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        secret: Secret | None = None,
    ) -> None:
        self.project_id = project_id
        self.settings = settings
        self.http = http
        self.redactor: Redactor = redactor or DefaultRedactor()
        self._auth_headers = dict(auth_headers or {})
        self._transport = transport
        self._post_init(secret)

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_config(
        cls,
        config: IntegrationConfig,
        *,
        project_id: str,
        secrets: SecretResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retry: RetryPolicy | None = None,
        sleep: SleepFn | None = None,
        redactor: Redactor | None = None,
    ) -> Self:
        if not config.enabled:
            raise IntegrationPolicyError(
                f"the {cls.provider} integration is disabled for this project",
                provider=cls.provider,
                operation="configure",
                remediation="enable the integration in the project settings",
            )
        settings = parse_settings(cls.settings_model, config.settings, provider=cls.provider)
        secret: Secret | None = None
        if config.secret_ref:
            resolver = secrets or DefaultSecretResolver()
            secret = resolver.resolve(config.secret_ref, provider=cls.provider)
        elif cls.requires_secret:
            raise IntegrationValidationError(
                f"the {cls.provider} integration needs secret_ref",
                provider=cls.provider,
                operation="configure",
                remediation="set secret_ref to env:NAME / file:/path / keyring:name",
            )
        base_url, headers = cls._connection(settings, secret)
        http = ProviderHttp(
            provider=cls.provider,
            base_url=base_url,
            headers=headers,
            timeout_s=getattr(settings, "timeout_s", 30.0),
            retry=retry,
            transport=transport,
            sleep=sleep,
        )
        return cls(
            project_id=project_id,
            settings=settings,
            http=http,
            auth_headers=headers,
            redactor=redactor,
            transport=transport,
            secret=secret,
        )

    @classmethod
    def _connection(cls, settings: Any, secret: Secret | None) -> tuple[str, dict[str, str]]:
        """Return (base_url, auth headers). Implemented by subclasses."""
        raise NotImplementedError

    def _post_init(self, secret: Secret | None) -> None:
        """Hook for clients that need the secret for something other than headers."""

    async def aclose(self) -> None:
        await self.http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ capabilities
    async def test_connection(self) -> IntegrationTestOut:
        raise UnsupportedOperationError(
            f"{self.provider} has no connection test", provider=self.provider, operation="test_connection"
        )

    async def deliver(
        self,
        payload: PublishPayload,
        authorization: PublishAuthorization,
        *,
        previous_external_id: str | None = None,
    ) -> DeliveryResult:
        require_authorization(self.provider, payload, authorization)
        raise UnsupportedOperationError(
            f"{self.provider} does not support {payload.target.kind}", provider=self.provider, operation="deliver"
        )

    def _check_target_provider(self, payload: PublishPayload) -> None:
        if payload.target.provider != self.provider:
            raise IntegrationPolicyError(
                "payload target belongs to a different provider", provider=self.provider, operation="deliver"
            )

    # ------------------------------------------------------------------ attachments
    def link_policy(self) -> LinkPolicy:
        return LinkPolicy(provider=self.provider)

    def attachment_auth_hosts(self) -> frozenset[str]:
        """Hosts that receive the provider credentials when downloading attachments."""
        return frozenset()

    def attachment_redirect_hosts(self) -> frozenset[str]:
        """Additional hosts an attachment download may be redirected to (without credentials)."""
        return frozenset()

    async def fetch_attachment(
        self,
        link: EvidenceLink,
        *,
        approval: ApprovalLike | None,
        case_id: str | None = None,
        max_bytes: int = MAX_ATTACHMENT_BYTES,
        now: datetime | None = None,
    ) -> FetchedAttachment:
        """Download one provider-hosted attachment after an explicit approval (never automatic).

        Credentials are only sent to the provider's own hosts; redirects are re-validated against
        an allowlist and never followed to private/loopback IP literals (TH-04).
        """
        if link.kind != "attachment" or not link.fetchable or not link.url:
            raise IntegrationPolicyError(
                "only provider-hosted attachments can be downloaded; issue links are never fetched",
                provider=self.provider,
                operation="fetch_attachment",
            )
        validate_attachment_approval(
            approval, provider=self.provider, project_id=self.project_id, url=link.url, case_id=case_id, now=now
        )
        policy = self.link_policy()
        start = urlsplit(link.url)
        if start.scheme != "https" or not policy.is_attachment((start.hostname or "").lower(), start.path or "/"):
            raise IntegrationPolicyError(
                "attachment URL is not hosted by the provider", provider=self.provider, operation="fetch_attachment"
            )
        allowed = policy.attachment_host_set() | self.attachment_redirect_hosts()
        auth_hosts = self.attachment_auth_hosts()
        url = link.url
        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(60.0),
            headers={"User-Agent": USER_AGENT},
        ) as client:
            for _hop in range(MAX_REDIRECTS + 1):
                parts = urlsplit(url)
                host = (parts.hostname or "").lower()
                if parts.scheme != "https" or host not in allowed or _is_private_literal(host):
                    raise IntegrationPolicyError(
                        "attachment download was redirected to a host outside the allowlist",
                        provider=self.provider,
                        operation="fetch_attachment",
                    )
                headers = dict(self._auth_headers) if host in auth_hosts else {}
                headers["Accept"] = "*/*"
                try:
                    async with client.stream("GET", url, headers=headers) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("location")
                            if not location:
                                raise IntegrationUnavailableError(
                                    "attachment redirect without location",
                                    provider=self.provider,
                                    operation="fetch_attachment",
                                )
                            url = urljoin(url, location)
                            continue
                        if response.status_code != 200:
                            raise error_for_status(self.provider, "fetch_attachment", response)
                        declared = response.headers.get("content-length")
                        if declared and declared.isdigit() and int(declared) > max_bytes:
                            raise PayloadTooLargeError(
                                f"attachment exceeds {max_bytes} bytes",
                                provider=self.provider,
                                operation="fetch_attachment",
                            )
                        buffer = bytearray()
                        async for chunk in response.aiter_bytes():
                            buffer.extend(chunk)
                            if len(buffer) > max_bytes:
                                raise PayloadTooLargeError(
                                    f"attachment exceeds {max_bytes} bytes",
                                    provider=self.provider,
                                    operation="fetch_attachment",
                                )
                        media_type = (response.headers.get("content-type") or "").split(";")[0].strip() or None
                        data = bytes(buffer)
                        return FetchedAttachment(
                            url=link.url,
                            sha256=hashlib.sha256(data).hexdigest(),
                            size_bytes=len(data),
                            media_type=media_type,
                            filename=_filename(link.url),
                            content=data,
                        )
                except httpx.TransportError:
                    raise IntegrationUnavailableError(
                        "attachment download failed", provider=self.provider, operation="fetch_attachment"
                    ) from None
        raise IntegrationPolicyError(
            "attachment download exceeded the redirect limit", provider=self.provider, operation="fetch_attachment"
        )


def _filename(url: str) -> str | None:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    cleaned = _FILENAME_RE.sub("_", name).strip("._")
    return cleaned[:200] or None


__all__ = ["MAX_ATTACHMENT_BYTES", "ProviderClient", "parse_settings"]
