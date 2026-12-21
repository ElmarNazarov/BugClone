# SPDX-License-Identifier: Apache-2.0
"""Provider clients. Construct them through :func:`bugclone_integrations.get_integration` or
``<Client>.from_config(IntegrationConfig, project_id=...)``."""

from bugclone_integrations.providers.base import ProviderClient
from bugclone_integrations.providers.github import GitHubClient
from bugclone_integrations.providers.gitlab import GitLabClient
from bugclone_integrations.providers.jira import JiraClient
from bugclone_integrations.providers.linear import LinearClient
from bugclone_integrations.providers.sentry import SentryClient, SentryImport
from bugclone_integrations.providers.slack import SlackClient
from bugclone_integrations.providers.tracing import JaegerClient, TempoClient

__all__ = [
    "GitHubClient",
    "GitLabClient",
    "JaegerClient",
    "JiraClient",
    "LinearClient",
    "ProviderClient",
    "SentryClient",
    "SentryImport",
    "SlackClient",
    "TempoClient",
]
