"""Mint test API tokens for synthetic accounts (seed-time fixture hook).

Usage: ``APP_TEST_MODE=1 python -m app.issue_tokens [account_id ...]``

Prints ``{"<account id>": "<token>"}`` on stdout for the trusted BugClone launcher, which keeps the
tokens in memory only. Previous tokens of the selected accounts are revoked. Refuses to run unless
``APP_TEST_MODE=1`` so that it cannot be used against a non-test deployment by accident.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys

from app.auth import token_digest
from app.db import connect

ACCOUNT_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
TOKEN_TTL_HOURS = 24


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if os.environ.get("APP_TEST_MODE") != "1":
        print("issue_tokens refused: APP_TEST_MODE=1 is required (test deployments only)", file=sys.stderr)
        return 2
    if any(not ACCOUNT_ID.fullmatch(a) for a in args):
        print("issue_tokens: invalid account id", file=sys.stderr)
        return 2
    with connect() as conn:
        if args:
            rows = conn.execute(
                "SELECT id FROM accounts WHERE active AND id = ANY(%s) ORDER BY id", (list(args),)
            ).fetchall()
        else:
            rows = conn.execute("SELECT id FROM accounts WHERE active ORDER BY id").fetchall()
        account_ids = [r["id"] for r in rows]
        missing = sorted(set(args) - set(account_ids))
        if missing:
            print(f"issue_tokens: {len(missing)} unknown or inactive account(s)", file=sys.stderr)
            return 1
        tokens: dict[str, str] = {}
        conn.execute("DELETE FROM api_tokens WHERE account_id = ANY(%s)", (account_ids,))
        for account_id in account_ids:
            token = "wct_" + secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO api_tokens (token_sha256, account_id, expires_at)"
                " VALUES (%s, %s, now() + make_interval(hours => %s))",
                (token_digest(token), account_id, TOKEN_TTL_HOURS),
            )
            tokens[account_id] = token
    sys.stdout.write(json.dumps(tokens, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
