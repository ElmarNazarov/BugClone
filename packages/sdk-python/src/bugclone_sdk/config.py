# SPDX-License-Identifier: Apache-2.0
"""Client configuration from the environment (implementation guide §4).

* ``BUGCLONE_API_URL`` (default ``http://127.0.0.1:7460``)
* ``BUGCLONE_TOKEN`` or the file ``{BUGCLONE_HOME}/token`` (written by ``bugclone init``)
* ``BUGCLONE_HOME`` (default ``~/.bugclone``)
* ``BUGCLONE_ALLOW_INSECURE_HTTP=1`` permits plain HTTP to non-loopback hosts (e.g. a compose network)
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

from bugclone_domain.errors import ValidationFailedError

DEFAULT_API_URL = "http://127.0.0.1:7460"
API_PREFIX = "/api/v1"
MAX_TOKEN_FILE_BYTES = 64 * 1024
_TRUE = {"1", "true", "yes", "on"}


def bugclone_home(explicit: str | os.PathLike[str] | None = None) -> Path:
    """Resolve ``{BUGCLONE_HOME}``: explicit value, then env, then ``~/.bugclone``."""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("BUGCLONE_HOME")
    return Path(env).expanduser() if env else Path.home() / ".bugclone"


def resolve_api_url(explicit: str | None = None) -> str:
    """API origin without trailing slash and without the ``/api/v1`` prefix."""
    url = (explicit or os.environ.get("BUGCLONE_API_URL") or DEFAULT_API_URL).strip().rstrip("/")
    if url.endswith(API_PREFIX):
        url = url[: -len(API_PREFIX)]
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationFailedError("API URL must be an absolute http(s) URL")
    if parts.username or parts.password:
        raise ValidationFailedError("API URL must not embed credentials")
    if parts.query or parts.fragment:
        raise ValidationFailedError("API URL must not contain a query or fragment")
    return url


def resolve_link(base_url: str, url: str) -> str:
    """Make an API-issued link absolute against the API origin ``base_url`` (as returned by
    :func:`resolve_api_url`).

    The API serves download links as server-relative paths that already include ``/api/v1``
    (``/api/v1/artifacts/{id}/download?token=...``). Absolute links are accepted only for the API's own origin:
    a link is a bearer capability and is never followed to another host.
    """
    parts = urlsplit(url)
    base = urlsplit(base_url)
    if parts.scheme or parts.netloc:
        if (parts.scheme.lower(), parts.netloc.lower()) != (base.scheme.lower(), base.netloc.lower()):
            raise ValidationFailedError("link points to another origin; refusing to follow it")
        return url
    if not url.startswith("/"):
        raise ValidationFailedError("link must be an absolute path on the API origin")
    return base_url.rstrip("/") + url


def read_token_file(home: Path) -> str | None:
    path = home / "token"
    try:
        if not path.is_file() or path.stat().st_size > MAX_TOKEN_FILE_BYTES:
            return None
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def resolve_token(explicit: str | None = None, *, home: str | os.PathLike[str] | None = None) -> str | None:
    """Token precedence: explicit argument, ``BUGCLONE_TOKEN``, then ``{BUGCLONE_HOME}/token``."""
    if explicit:
        return explicit.strip() or None
    env = os.environ.get("BUGCLONE_TOKEN")
    if env and env.strip():
        return env.strip()
    return read_token_file(bugclone_home(home))


def is_loopback_host(host: str) -> bool:
    if host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def insecure_http_allowed(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return explicit
    return os.environ.get("BUGCLONE_ALLOW_INSECURE_HTTP", "").strip().lower() in _TRUE


def check_transport_security(url: str, *, allow_insecure_http: bool | None = None) -> None:
    """Refuse plain HTTP to non-loopback hosts unless explicitly allowed (FR-47, NFR-25)."""
    parts = urlsplit(url)
    if (
        parts.scheme == "http"
        and not is_loopback_host(parts.hostname or "")
        and not insecure_http_allowed(allow_insecure_http)
    ):
        raise ValidationFailedError(
            "refusing plain HTTP to a non-loopback API host; use https:// or set BUGCLONE_ALLOW_INSECURE_HTTP=1 "
            "for a trusted private network"
        )
