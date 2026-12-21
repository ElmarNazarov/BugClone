# SPDX-License-Identifier: Apache-2.0
"""HTTP helpers: header and URL redaction (Master §12.2: strip credentials, query/token values,
cookies and auth headers)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from bugclone_domain.enums import FindingKind
from bugclone_privacy.keys import classify_key
from bugclone_privacy.scanner import placeholder, scan_text

_SENSITIVE_HEADERS: dict[str, FindingKind] = {
    "authorization": FindingKind.AUTH_HEADER,
    "proxy-authorization": FindingKind.AUTH_HEADER,
    "x-forwarded-authorization": FindingKind.AUTH_HEADER,
    "www-authenticate": FindingKind.AUTH_HEADER,
    "proxy-authenticate": FindingKind.AUTH_HEADER,
    "cookie": FindingKind.COOKIE,
    "set-cookie": FindingKind.COOKIE,
    "set-cookie2": FindingKind.COOKIE,
    "x-api-key": FindingKind.API_KEY,
    "api-key": FindingKind.API_KEY,
    "apikey": FindingKind.API_KEY,
    "x-goog-api-key": FindingKind.API_KEY,
    "x-functions-key": FindingKind.API_KEY,
    "ocp-apim-subscription-key": FindingKind.API_KEY,
    "x-amz-security-token": FindingKind.TOKEN,
    "x-auth-token": FindingKind.TOKEN,
    "x-access-token": FindingKind.TOKEN,
    "x-refresh-token": FindingKind.TOKEN,
    "x-csrf-token": FindingKind.TOKEN,
    "x-xsrf-token": FindingKind.TOKEN,
    "csrf-token": FindingKind.TOKEN,
    "x-vault-token": FindingKind.TOKEN,
    "x-gitlab-token": FindingKind.TOKEN,
    "private-token": FindingKind.TOKEN,
    "job-token": FindingKind.TOKEN,
    "x-github-token": FindingKind.TOKEN,
    "x-hub-signature": FindingKind.TOKEN,
    "x-hub-signature-256": FindingKind.TOKEN,
    "x-slack-signature": FindingKind.TOKEN,
    "x-signature": FindingKind.TOKEN,
    "x-session-id": FindingKind.TOKEN,
    "x-session-token": FindingKind.TOKEN,
    "x-client-secret": FindingKind.API_KEY,
}


def header_kind(name: str) -> FindingKind | None:
    """Kind of secret a header with this name carries, if any."""
    lowered = name.strip().lower()
    if lowered in _SENSITIVE_HEADERS:
        return _SENSITIVE_HEADERS[lowered]
    return classify_key(lowered)


def redact_header_value(
    name: str, value: str, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()
) -> str:
    kind = header_kind(name)
    if kind is not None:
        return placeholder(kind.value) if value else value
    if value.lower().startswith(("http://", "https://")):
        return redact_url(value, canaries=canaries, sensitive_values=sensitive_values)
    return str(scan_text(value, canaries=canaries, sensitive_values=sensitive_values).redacted)


def redact_headers(
    headers: Mapping[str, str], *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()
) -> dict[str, str]:
    """Return a copy of ``headers`` with credential headers replaced by typed placeholders and
    every other value scanned (URLs in ``Referer``/``Location`` have their secrets removed)."""
    canary_list = list(canaries)
    values = list(sensitive_values)
    return {
        str(name): redact_header_value(str(name), str(value), canaries=canary_list, sensitive_values=values)
        for name, value in headers.items()
    }


def redact_url(url: str, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> str:
    """Remove passwords/credentials from the userinfo, secret query and fragment parameter values
    (by parameter name and by content, including percent-encoded and nested URLs), and personal
    data anywhere in the URL. Structure, host, path and parameter names are kept."""
    return str(scan_text(url, canaries=canaries, sensitive_values=sensitive_values).redacted)
