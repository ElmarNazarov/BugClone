# SPDX-License-Identifier: Apache-2.0
"""Upstream egress policy for record mode and the HTTP fault proxy (TH-04, TH-08).

Default deny: an upstream is reachable only if its host is listed explicitly in the allowlist
(``host``, ``host:port`` or ``*.suffix``). Link-local and cloud metadata addresses are always denied,
also when a listed DNS name resolves to them.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterable
from urllib.parse import urlsplit

from bugclone_domain.errors import PolicyDeniedError

_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata", "instance-data"})


def _always_denied(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    return addr in ipaddress.ip_network("fd00:ec2::/64") if addr.version == 6 else False


def _allowed(host: str, port: int, allowlist: Iterable[str]) -> bool:
    host = host.lower().rstrip(".")
    for raw in allowlist:
        entry = raw.strip().lower()
        if not entry:
            continue
        e_host, _, e_port = entry.rpartition(":") if entry.count(":") == 1 else (entry, "", "")
        if e_port and not e_port.isdigit():
            e_host, e_port = entry, ""
        if e_port and int(e_port) != port:
            continue
        if e_host.startswith("*."):
            if host.endswith(e_host[1:]) and host != e_host[2:]:
                return True
        elif host == e_host:
            return True
    return False


def check_upstream(url: str, allowlist: Iterable[str], *, resolve: bool = True) -> str:
    """Validate ``url`` against the allowlist; returns the normalized origin ``scheme://host:port``."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise PolicyDeniedError("upstream must be an http(s) URL", details={"reason": "scheme"})
    if parts.username or parts.password:
        raise PolicyDeniedError("upstream URL must not embed credentials", details={"reason": "userinfo"})
    host = parts.hostname or ""
    if not host:
        raise PolicyDeniedError("upstream URL has no host", details={"reason": "host"})
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if host.lower() in _METADATA_HOSTS:
        raise PolicyDeniedError("metadata endpoints are never allowed", details={"reason": "metadata"})
    allow = list(allowlist)
    if not _allowed(host, port, allow):
        raise PolicyDeniedError(
            "upstream host is not in the dependency egress allowlist",
            details={"reason": "not_allowlisted", "host": host, "port": port},
        )
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    if literal is not None:
        addresses = [literal]
    elif resolve:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise PolicyDeniedError("upstream host does not resolve", details={"reason": "dns"}) from exc
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0]))
            except ValueError:
                continue
    for addr in addresses:
        if _always_denied(addr):
            raise PolicyDeniedError(
                "upstream resolves to a link-local / metadata address", details={"reason": "link_local"}
            )
    return f"{parts.scheme}://{host}:{port}"
