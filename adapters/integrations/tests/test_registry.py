# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.api import IntegrationConfig
from bugclone_integrations.errors import (
    IntegrationNotFoundError,
    IntegrationPolicyError,
    IntegrationValidationError,
    UnsupportedOperationError,
)
from bugclone_integrations.providers.github import GitHubClient
from bugclone_integrations.registry import (
    FEATURES,
    capability_matrix,
    get_integration,
    integration_out,
    list_integrations,
    provider_settings_schema,
    validate_integration_config,
)

PROVIDERS = {"github", "gitlab", "jira", "linear", "slack", "sentry", "jaeger", "tempo", "otlp"}


@pytest.mark.req("FP-21", "FP-22", "FR-42")
def test_registry_lists_every_provider_with_manifest() -> None:
    assert {d.provider for d in list_integrations()} == PROVIDERS
    for descriptor in list_integrations():
        manifest = descriptor.manifest
        assert manifest.kind == "integration"
        assert manifest.name == f"integration.{descriptor.provider}"
        assert manifest.tested_versions["live_verified"] == "false"
        assert set(descriptor.capabilities) == set(FEATURES)
        reports = descriptor.capability_reports()
        assert len(reports) == len(FEATURES)
        assert all(r.component.startswith(f"integration.{descriptor.provider}.") for r in reports)


@pytest.mark.req("FP-21", "FP-22")
def test_capability_matrix_is_honest() -> None:
    matrix = capability_matrix()
    assert matrix["github"]["create_pull_request"] == "supported"
    assert matrix["gitlab"]["create_pull_request"] == "unsupported"
    assert matrix["jira"]["publish_check_run"] == "unsupported"
    assert matrix["slack"]["chat_notification"] == "supported"
    assert matrix["slack"]["import_issue"] == "unsupported"
    assert matrix["sentry"]["import_events"] == "supported"
    assert matrix["otlp"]["inbound_webhook"] == "unsupported"
    for provider in ("github", "gitlab", "jira", "linear", "slack", "sentry"):
        assert get_integration(provider).supports_webhooks
    unsupported = next(r for r in get_integration("gitlab").capability_reports() if r.level == SupportLevel.UNSUPPORTED)
    assert unsupported.detail


@pytest.mark.req("FP-21")
def test_unknown_provider_is_typed_not_found() -> None:
    with pytest.raises(IntegrationNotFoundError):
        get_integration("bitbucket")
    assert get_integration(" GitHub ").provider == "github"


@pytest.mark.req("FP-21", "NFR-20", "TH-13")
@pytest.mark.parametrize(
    "settings",
    [
        {"token": "anything"},
        {"repositories": ["acme/shop"], "note": "ghp_abcdefghijklmnopqrstuvwxyz0123456789"},
        {"api_url": "https://user:pw@api.github.com"},
    ],
)
def test_validate_config_rejects_secrets_in_settings(settings: dict) -> None:
    config = IntegrationConfig(settings=settings, secret_ref="env:GITHUB_TOKEN")
    with pytest.raises(IntegrationValidationError) as info:
        validate_integration_config("github", config)
    assert "ghp_" not in str(info.value) and "user:pw" not in str(info.value)


@pytest.mark.req("FP-21", "NFR-20")
def test_validate_config_checks_refs_settings_and_webhook_support() -> None:
    ok = validate_integration_config(
        "github", IntegrationConfig(settings={"repositories": ["acme/shop"]}, secret_ref="env:GITHUB_TOKEN")
    )
    assert ok.repositories == ["acme/shop"]  # type: ignore[attr-defined]
    with pytest.raises(IntegrationValidationError):
        validate_integration_config("github", IntegrationConfig(secret_ref="ghp_literal_token_value_here_123456"))
    with pytest.raises(IntegrationValidationError):
        validate_integration_config("github", IntegrationConfig(settings={}))  # enabled without secret_ref
    with pytest.raises(IntegrationValidationError):
        validate_integration_config(
            "github", IntegrationConfig(settings={"api_url": "http://api.github.com"}, secret_ref="env:T")
        )
    with pytest.raises(IntegrationValidationError):
        validate_integration_config(
            "jaeger", IntegrationConfig(settings={"base_url": "https://j.example"}, webhook_secret_ref="env:W")
        )
    assert validate_integration_config("otlp", IntegrationConfig(settings={}))
    # Lab-network endpoints need an explicit opt-in for plain http.
    validate_integration_config("jaeger", IntegrationConfig(settings={"base_url": "http://127.0.0.1:16686"}))
    with pytest.raises(IntegrationValidationError):
        validate_integration_config("jaeger", IntegrationConfig(settings={"base_url": "http://jaeger.lan:16686"}))
    validate_integration_config(
        "jaeger", IntegrationConfig(settings={"base_url": "http://jaeger.lan:16686", "allow_insecure_http": True})
    )


@pytest.mark.req("FP-21", "FR-42")
def test_integration_out_never_claims_live_verification() -> None:
    config = IntegrationConfig(settings={"repositories": ["acme/shop"]}, secret_ref="env:GITHUB_TOKEN")
    out = integration_out("prj_1", "github", config, last_test_ok=True)
    assert out.live_verified is False and out.has_secret is True and out.last_test_ok is True
    assert out.settings["repositories"] == ["acme/shop"]
    assert "secret_ref" not in out.settings
    assert provider_settings_schema("sentry")["required"] == ["organization"]


@pytest.mark.req("FP-21")
async def test_descriptor_builds_clients(secrets) -> None:
    descriptor = get_integration("github")
    client = descriptor.client(
        IntegrationConfig(settings={"repositories": ["acme/shop"]}, secret_ref="env:GITHUB_TOKEN_T"),
        project_id="prj",
        secrets=secrets,
    )
    assert isinstance(client, GitHubClient)
    await client.aclose()
    with pytest.raises(IntegrationPolicyError):
        descriptor.client(
            IntegrationConfig(enabled=False, secret_ref="env:GITHUB_TOKEN_T"), project_id="p", secrets=secrets
        )
    with pytest.raises(UnsupportedOperationError):
        get_integration("otlp").client(IntegrationConfig(), project_id="p")
