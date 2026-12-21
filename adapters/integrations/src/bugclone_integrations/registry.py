# SPDX-License-Identifier: Apache-2.0
"""Provider registry: ``get_integration(provider)`` -> descriptor with manifest, capability matrix,
settings model, client factory and webhook support (FP-21).

Support levels are honest: everything is verified with recorded HTTP fixtures (respx); nothing is
marked live-verified, which is why :func:`integration_out` always reports ``live_verified=False``
(stage 23 gate: live verification status is documented separately).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel

from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.api import IntegrationConfig, IntegrationOut
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport
from bugclone_domain.version import TOOL_VERSION
from bugclone_integrations.errors import (
    IntegrationNotFoundError,
    IntegrationValidationError,
    UnsupportedOperationError,
)
from bugclone_integrations.http import RetryPolicy, SleepFn
from bugclone_integrations.providers.base import ProviderClient, parse_settings
from bugclone_integrations.providers.github import GitHubClient
from bugclone_integrations.providers.gitlab import GitLabClient
from bugclone_integrations.providers.jira import JiraClient
from bugclone_integrations.providers.linear import LinearClient
from bugclone_integrations.providers.sentry import SentryClient
from bugclone_integrations.providers.slack import SlackClient
from bugclone_integrations.providers.tracing import JaegerClient, TempoClient
from bugclone_integrations.redaction import HARD_SECRET_KINDS, DefaultRedactor, Redactor, redact_structure
from bugclone_integrations.secrets import SecretRef, SecretResolver
from bugclone_integrations.settings import OtlpFileSettings

#: Feature names of the capability matrix (spec FP-21/FP-22).
FEATURES: tuple[str, ...] = (
    "import_issue",
    "import_comments",
    "evidence_links",
    "attachment_download",
    "publish_comment",
    "publish_check_run",
    "create_pull_request",
    "chat_notification",
    "inbound_webhook",
    "import_events",
    "import_traces",
    "connection_test",
)

S, U = SupportLevel.SUPPORTED, SupportLevel.UNSUPPORTED


def _caps(**supported: SupportLevel) -> dict[str, SupportLevel]:
    return {name: supported.get(name, U) for name in FEATURES}


@dataclass(frozen=True)
class IntegrationDescriptor:
    provider: str
    display_name: str
    description: str
    settings_model: type[BaseModel]
    client_class: type[ProviderClient] | None
    capabilities: Mapping[str, SupportLevel]
    secret_required: bool
    secret_description: str
    token_scopes: tuple[str, ...] = ()
    webhook_auth: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def manifest(self) -> AdapterManifest:
        supported = [k for k, v in self.capabilities.items() if v is SupportLevel.SUPPORTED]
        experimental = [k for k, v in self.capabilities.items() if v is SupportLevel.EXPERIMENTAL]
        unsupported = [k for k, v in self.capabilities.items() if v in (SupportLevel.UNSUPPORTED, SupportLevel.BLOCKED)]
        return AdapterManifest(
            kind="integration",
            name=f"integration.{self.provider}",
            version=TOOL_VERSION,
            description=self.description,
            required_host=["network"] if self.client_class is not None else [],
            supported_features=supported,
            unsupported_features=unsupported,
            experimental_features=experimental,
            required_capabilities=list(self.token_scopes),
            tested_versions={"verification": "recorded-http-fixtures", "live_verified": "false"},
            trusted=True,
        )

    @property
    def supports_webhooks(self) -> bool:
        return self.capabilities.get("inbound_webhook") is SupportLevel.SUPPORTED

    def supports(self, feature: str) -> bool:
        return self.capabilities.get(feature) is SupportLevel.SUPPORTED

    def capability_reports(self) -> list[CapabilityReport]:
        reports = []
        for feature in FEATURES:
            level = self.capabilities.get(feature, U)
            reports.append(
                CapabilityReport(
                    component=f"integration.{self.provider}.{feature}",
                    level=level,
                    detail=(
                        "verified against recorded HTTP fixtures; not live-verified"
                        if level is SupportLevel.SUPPORTED
                        else f"{self.display_name} integration does not provide {feature.replace('_', ' ')}"
                    ),
                    remediation=None if level is SupportLevel.SUPPORTED else _REMEDIATION.get(feature),
                    version=TOOL_VERSION,
                )
            )
        return reports

    def validate_config(self, config: IntegrationConfig) -> BaseModel:
        return validate_integration_config(self.provider, config)

    def client(
        self,
        config: IntegrationConfig,
        *,
        project_id: str,
        secrets: SecretResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retry: RetryPolicy | None = None,
        sleep: SleepFn | None = None,
        redactor: Redactor | None = None,
    ) -> ProviderClient:
        if self.client_class is None:
            raise UnsupportedOperationError(
                f"{self.display_name} has no network client; import files with the offline importer",
                provider=self.provider,
                operation="client",
                remediation="use bugclone_integrations.traces.import_trace_file for OTLP JSON files",
            )
        self.validate_config(config)
        return self.client_class.from_config(
            config,
            project_id=project_id,
            secrets=secrets,
            transport=transport,
            retry=retry,
            sleep=sleep,
            redactor=redactor,
        )


_REMEDIATION = {
    "create_pull_request": "fix proposals are published as GitHub draft pull requests",
    "publish_check_run": "check runs are GitHub-only; use publish_comment elsewhere",
    "inbound_webhook": "poll with import_issue instead",
    "attachment_download": "attach files to the case manually",
}

_DESCRIPTORS: dict[str, IntegrationDescriptor] = {
    d.provider: d
    for d in (
        IntegrationDescriptor(
            provider="github",
            display_name="GitHub",
            description="GitHub issues import, sanitized comment/check-run publishing, draft fix PRs, signed webhooks",
            settings_model=GitHubClient.settings_model,
            client_class=GitHubClient,
            capabilities=_caps(
                import_issue=S,
                import_comments=S,
                evidence_links=S,
                attachment_download=S,
                publish_comment=S,
                publish_check_run=S,
                create_pull_request=S,
                inbound_webhook=S,
                connection_test=S,
            ),
            secret_required=True,
            secret_description="fine-grained PAT or GitHub App installation token",
            token_scopes=(
                "issues:read (import)",
                "issues:write (publish comment)",
                "checks:write (check run, GitHub App only)",
                "contents:write + pull_requests:write (draft fix PR)",
            ),
            webhook_auth="X-Hub-Signature-256 (HMAC-SHA256) + X-GitHub-Delivery replay protection",
        ),
        IntegrationDescriptor(
            provider="gitlab",
            display_name="GitLab",
            description="GitLab issues/notes import and sanitized note publishing, token-verified webhooks",
            settings_model=GitLabClient.settings_model,
            client_class=GitLabClient,
            capabilities=_caps(
                import_issue=S,
                import_comments=S,
                evidence_links=S,
                attachment_download=S,
                publish_comment=S,
                inbound_webhook=S,
                connection_test=S,
            ),
            secret_required=True,
            secret_description="project/group/personal access token",
            token_scopes=("read_api (import)", "api (publish note)"),
            webhook_auth="X-Gitlab-Token (constant-time) + Idempotency-Key / X-Gitlab-Event-UUID replay protection",
            notes=("merge-request creation is not implemented; fix proposals target GitHub only",),
        ),
        IntegrationDescriptor(
            provider="jira",
            display_name="Jira Cloud",
            description="Jira Cloud REST v3 import and ADF comment publishing, signed webhooks",
            settings_model=JiraClient.settings_model,
            client_class=JiraClient,
            capabilities=_caps(
                import_issue=S,
                import_comments=S,
                evidence_links=S,
                attachment_download=S,
                publish_comment=S,
                inbound_webhook=S,
                connection_test=S,
            ),
            secret_required=True,
            secret_description="Atlassian API token (basic auth with e-mail) or OAuth 2.0 (3LO) access token",
            token_scopes=("read:jira-work (import)", "write:jira-work (publish comment)"),
            webhook_auth="X-Hub-Signature sha256 HMAC + X-Atlassian-Webhook-Identifier replay protection",
        ),
        IntegrationDescriptor(
            provider="linear",
            display_name="Linear",
            description="Linear GraphQL import and comment publishing, Linear-Signature webhooks",
            settings_model=LinearClient.settings_model,
            client_class=LinearClient,
            capabilities=_caps(
                import_issue=S,
                import_comments=S,
                evidence_links=S,
                attachment_download=S,
                publish_comment=S,
                inbound_webhook=S,
                connection_test=S,
            ),
            secret_required=True,
            secret_description="Linear personal API key or OAuth access token",
            token_scopes=("read (import)", "comments:create (publish comment)"),
            webhook_auth="Linear-Signature HMAC-SHA256 + webhookTimestamp tolerance + Linear-Delivery",
        ),
        IntegrationDescriptor(
            provider="slack",
            display_name="Slack",
            description="Opt-in sanitized notifications (incoming webhook or chat.postMessage), signed requests",
            settings_model=SlackClient.settings_model,
            client_class=SlackClient,
            capabilities=_caps(chat_notification=S, inbound_webhook=S, connection_test=S),
            secret_required=True,
            secret_description="incoming-webhook URL (mode incoming_webhook) or bot token (mode bot)",
            token_scopes=("chat:write (bot mode)",),
            webhook_auth="X-Slack-Signature v0 HMAC + X-Slack-Request-Timestamp tolerance + event_id dedup",
        ),
        IntegrationDescriptor(
            provider="sentry",
            display_name="Sentry",
            description="Sentry issue/event import as sanitized evidence observations, signed webhooks",
            settings_model=SentryClient.settings_model,
            client_class=SentryClient,
            capabilities=_caps(import_issue=S, evidence_links=S, import_events=S, inbound_webhook=S, connection_test=S),
            secret_required=True,
            secret_description="Sentry auth token / internal integration token",
            token_scopes=("event:read", "org:read"),
            webhook_auth="Sentry-Hook-Signature HMAC-SHA256 + Sentry-Hook-Timestamp + Request-ID",
            notes=("offline event JSON import needs no account: sentry_events.import_sentry_event",),
        ),
        IntegrationDescriptor(
            provider="jaeger",
            display_name="Jaeger",
            description="Fetch a trace from the Jaeger query API and import it as observations",
            settings_model=JaegerClient.settings_model,
            client_class=JaegerClient,
            capabilities=_caps(import_traces=S, connection_test=S),
            secret_required=False,
            secret_description="optional bearer token when auth_scheme=bearer",
            notes=("trace JSON exports can be imported offline: traces.import_trace_file",),
        ),
        IntegrationDescriptor(
            provider="tempo",
            display_name="Grafana Tempo",
            description="Fetch a trace from the Tempo HTTP API (OTLP JSON) and import it as observations",
            settings_model=TempoClient.settings_model,
            client_class=TempoClient,
            capabilities=_caps(import_traces=S, connection_test=S),
            secret_required=False,
            secret_description="optional bearer token when auth_scheme=bearer",
        ),
        IntegrationDescriptor(
            provider="otlp",
            display_name="OTLP JSON file",
            description="Offline OTLP/JSON trace file import (no collector or account required)",
            settings_model=OtlpFileSettings,
            client_class=None,
            capabilities=_caps(import_traces=S),
            secret_required=False,
            secret_description="none",
        ),
    )
}


def get_integration(provider: str) -> IntegrationDescriptor:
    descriptor = _DESCRIPTORS.get(provider.strip().lower()) if isinstance(provider, str) else None
    if descriptor is None:
        raise IntegrationNotFoundError(
            "unknown integration provider",
            provider=str(provider)[:40],
            operation="get_integration",
            remediation=f"use one of: {', '.join(sorted(_DESCRIPTORS))}",
        )
    return descriptor


def list_integrations() -> list[IntegrationDescriptor]:
    return [_DESCRIPTORS[name] for name in sorted(_DESCRIPTORS)]


def capability_matrix() -> dict[str, dict[str, str]]:
    """``{provider: {feature: support_level}}`` for docs, ``bugclone doctor`` and the API."""
    return {d.provider: {f: d.capabilities[f].value for f in FEATURES} for d in list_integrations()}


_SETTINGS_SCAN_REDACTOR = DefaultRedactor(
    redact_emails=False, redact_phone_numbers=False, redact_ip_addresses=False, redact_high_entropy=True
)


def validate_integration_config(provider: str, config: IntegrationConfig) -> BaseModel:
    """Validate settings and secret references; reject secrets pasted into ``settings``."""
    descriptor = get_integration(provider)
    _, findings, _ = redact_structure(config.settings, _SETTINGS_SCAN_REDACTOR)
    leaked = sorted(
        f.kind for f in findings if f.kind in HARD_SECRET_KINDS or f.kind in ("sensitive_field", "high_entropy")
    )
    if leaked:
        raise IntegrationValidationError(
            "integration settings appear to contain a secret; store it outside BugClone and pass secret_ref",
            provider=descriptor.provider,
            operation="configure",
            details={"finding_kinds": leaked},
            remediation="use secret_ref=env:NAME (or file:/path, keyring:name) for credentials",
        )
    settings = parse_settings(descriptor.settings_model, config.settings, provider=descriptor.provider)
    for field_name in ("secret_ref", "webhook_secret_ref"):
        ref = getattr(config, field_name)
        if ref is None:
            continue
        try:
            SecretRef.parse(ref)
        except ValidationFailedError as exc:
            raise IntegrationValidationError(
                f"{field_name}: {exc.message}",
                provider=descriptor.provider,
                operation="configure",
                details={"field": field_name},
            ) from None
    if config.enabled and descriptor.secret_required and not config.secret_ref:
        raise IntegrationValidationError(
            f"the {descriptor.display_name} integration needs secret_ref ({descriptor.secret_description})",
            provider=descriptor.provider,
            operation="configure",
            details={"field": "secret_ref"},
        )
    if config.webhook_secret_ref and not descriptor.supports_webhooks:
        raise IntegrationValidationError(
            f"{descriptor.display_name} has no inbound webhooks; remove webhook_secret_ref",
            provider=descriptor.provider,
            operation="configure",
            details={"field": "webhook_secret_ref"},
        )
    return settings


def integration_out(
    project_id: str,
    provider: str,
    config: IntegrationConfig,
    *,
    last_test_ok: bool | None = None,
) -> IntegrationOut:
    """Public view of a stored config: settings echo (no secrets), ``has_secret`` and honest live status."""
    descriptor = get_integration(provider)
    settings = descriptor.settings_model.model_validate(dict(config.settings)).model_dump(mode="json")
    return IntegrationOut(
        project_id=project_id,
        provider=descriptor.provider,
        enabled=config.enabled,
        settings=settings,
        has_secret=bool(config.secret_ref),
        last_test_ok=last_test_ok,
        live_verified=False,
    )


def provider_settings_schema(provider: str) -> dict[str, Any]:
    return get_integration(provider).settings_model.model_json_schema()


__all__ = [
    "FEATURES",
    "IntegrationDescriptor",
    "capability_matrix",
    "get_integration",
    "integration_out",
    "list_integrations",
    "provider_settings_schema",
    "validate_integration_config",
]
