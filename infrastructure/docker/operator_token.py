# SPDX-License-Identifier: Apache-2.0
"""Mint a personal operator token for the local Docker stack (runs INSIDE the API container).

The API accepts the bootstrap token only from loopback clients and the MCP server refuses it from
non-loopback clients, so in the containerized stack (where the host CLI, the web UI and the MCP
server all reach the API through Docker networking) the bootstrap token is never used directly.
Instead ``scripts/dev/stack.py`` runs this script with ``docker compose exec -T api``: it reads the
bootstrap token from ``$BUGCLONE_HOME/token``, calls the API on 127.0.0.1 (loopback), and asks
``POST /api/v1/tokens`` for a personal (``kind=user``) token of the same local owner with the same
scopes and a bounded lifetime. The new token is revocable (``DELETE /tokens/{id}``) and is not a
bootstrap token.

Output: one JSON object on stdout, ``{"id", "token", "expires_at", "scopes"}``. Nothing is logged;
errors print only a code and the HTTP status on stderr. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

API = "http://127.0.0.1:{port}/api/v1"
TIMEOUT_S = 15.0
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2


class TokenError(Exception):
    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _call(base: str, token: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - fixed loopback URL
        base + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Idempotency-Key": os.urandom(16).hex(),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310 - fixed loopback URL
            return json.loads(response.read(1_048_576).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise TokenError("api_error", exc.code) from None
    except (urllib.error.URLError, OSError):
        raise TokenError("api_unreachable") from None


def mint(*, home: Path, port: int, name: str, days: int) -> dict[str, Any]:
    token_file = home / "token"
    if not token_file.is_file():
        raise TokenError("bootstrap_token_missing")
    bootstrap = token_file.read_text(encoding="utf-8").strip()
    if not bootstrap:
        raise TokenError("bootstrap_token_missing")
    base = API.format(port=port)
    me = _call(base, bootstrap, "GET", "/me")
    if not isinstance(me, dict) or not me.get("is_bootstrap_admin"):
        raise TokenError("not_bootstrap_admin")
    scopes = me.get("token_scopes")
    if not isinstance(scopes, list) or not scopes:
        raise TokenError("no_scopes")
    out = _call(
        base,
        bootstrap,
        "POST",
        "/tokens",
        {"name": name, "kind": "user", "scopes": scopes, "expires_in_days": days},
    )
    if not isinstance(out, dict) or not out.get("token"):
        raise TokenError("no_token_returned")
    return {
        "id": out.get("id"),
        "token": out["token"],
        "expires_at": out.get("expires_at"),
        "scopes": out.get("scopes", []),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mint a personal operator token (run inside the API container).")
    parser.add_argument("--name", default="local-operator", help="token name shown in GET /tokens")
    parser.add_argument("--days", type=int, default=30, help="lifetime in days (1..365)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("BUGCLONE_PORT", "7460")))
    parser.add_argument("--home", type=Path, default=Path(os.environ.get("BUGCLONE_HOME", "/var/lib/bugclone")))
    args = parser.parse_args(argv)
    if not 1 <= args.days <= 365 or not 1 <= len(args.name) <= 100:
        print("error: invalid_arguments", file=sys.stderr)
        return EXIT_FAILED
    try:
        result = mint(home=args.home, port=args.port, name=args.name, days=args.days)
    except TokenError as exc:
        suffix = f" (HTTP {exc.status})" if exc.status else ""
        print(f"error: {exc.code}{suffix}", file=sys.stderr)
        return EXIT_BLOCKED if exc.code in ("bootstrap_token_missing", "api_unreachable") else EXIT_FAILED
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
