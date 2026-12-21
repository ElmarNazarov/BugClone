# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures. Test modules use fixtures only (``--import-mode=importlib`` forbids sibling imports)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpcore._backends.anyio import AnyIOBackend
from httpcore._backends.auto import AutoBackend
from httpcore._backends.sync import SyncBackend

from bugclone_domain.enums import ApprovalStatus, ApprovalType
from bugclone_domain.models.api import IntegrationConfig
from bugclone_domain.models.approvals import ApprovalRecord, ApprovalScope
from bugclone_integrations.http import RetryPolicy
from bugclone_integrations.secrets import DefaultSecretResolver

PROJECT_ID = "prj_integration_tests"
NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)

#: Fake credentials (never real). Kept in one place so tests can assert they never leak.
TOKENS = {
    "GITHUB_TOKEN_T": "test-gh-credential-value-0001",
    "GITLAB_TOKEN_T": "test-gl-credential-value-0002",
    "JIRA_TOKEN_T": "test-jira-credential-value-0003",
    "LINEAR_TOKEN_T": "test-linear-credential-value-0004",
    "SLACK_BOT_T": "test-slack-bot-credential-0005",
    "SLACK_WEBHOOK_T": "https://hooks.slack.com/services/T000TEST/B000TEST/testwebhookpathvalue",
    "SENTRY_TOKEN_T": "test-sentry-credential-value-0006",
    "TRACE_TOKEN_T": "test-trace-credential-value-0007",
    "WEBHOOK_SECRET_T": "It's a Secret to Everybody",
    "SLACK_SIGNING_T": "8f742231b10e8888abcd99yyyzzz85a5",
}


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if any test opens a real TCP connection (respx intercepts above this layer)."""

    async def refuse_async(self: Any, host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"real network access attempted in tests: {host}:{port}")

    def refuse_sync(self: Any, host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"real network access attempted in tests: {host}:{port}")

    monkeypatch.setattr(AutoBackend, "connect_tcp", refuse_async)
    monkeypatch.setattr(AnyIOBackend, "connect_tcp", refuse_async)
    monkeypatch.setattr(SyncBackend, "connect_tcp", refuse_sync)


@pytest.fixture
def project_id() -> str:
    return PROJECT_ID


@pytest.fixture
def now() -> datetime:
    return NOW


@pytest.fixture
def tokens() -> dict[str, str]:
    return dict(TOKENS)


@pytest.fixture
def secrets() -> DefaultSecretResolver:
    return DefaultSecretResolver(env=dict(TOKENS))


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def fake_sleep(sleeps: list[float]) -> Callable[[float], Any]:
    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return _sleep


@pytest.fixture
def retry() -> RetryPolicy:
    return RetryPolicy(max_attempts=3, base_delay_s=0.01, max_delay_s=0.05, max_retry_after_s=60)


@pytest.fixture
def make_client(secrets: DefaultSecretResolver, retry: RetryPolicy, fake_sleep: Any) -> Callable[..., Any]:
    """Build a provider client from an ``IntegrationConfig`` the way the API does."""

    def factory(
        client_class: type,
        settings: dict[str, Any],
        *,
        secret_ref: str | None = None,
        enabled: bool = True,
        **kwargs: Any,
    ) -> Any:
        config = IntegrationConfig(enabled=enabled, settings=settings, secret_ref=secret_ref)
        return client_class.from_config(
            config, project_id=PROJECT_ID, secrets=secrets, retry=retry, sleep=fake_sleep, **kwargs
        )

    return factory


@pytest.fixture
def make_approval() -> Callable[..., ApprovalRecord]:
    """Build an ``ApprovalRecord`` for a scope, approved by a human unless told otherwise."""

    def factory(
        scope: ApprovalScope,
        *,
        status: ApprovalStatus = ApprovalStatus.APPROVED,
        approved_by: str | None = "usr_human_reviewer",
        expires_at: datetime | None = None,
        approval_type: ApprovalType | None = None,
        scope_hash: str | None = None,
        project_id: str | None = None,
        approval_id: str = "apr_test_0001",
    ) -> ApprovalRecord:
        return ApprovalRecord(
            id=approval_id,
            project_id=project_id or scope.project_id,
            case_id=scope.case_id,
            run_id=scope.run_id,
            approval_type=approval_type or scope.approval_type,
            scope=scope,
            scope_hash=scope_hash or scope.scope_hash(),
            status=status,
            requested_by="svc_agent",
            approved_by=approved_by if status == ApprovalStatus.APPROVED else None,
            single_use=True,
            created_at=NOW - timedelta(minutes=5),
            expires_at=expires_at or (NOW + timedelta(hours=1)),
            decided_at=NOW - timedelta(minutes=1) if status == ApprovalStatus.APPROVED else None,
        )

    return factory
