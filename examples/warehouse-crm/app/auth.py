"""Bearer-token authentication and role-based permissions.

Tokens are random test tokens minted at seed time by ``python -m app.issue_tokens``; only their
SHA-256 digests are stored. A token is never logged or echoed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum

import psycopg
from psycopg.rows import DictRow

from app.errors import ApiError


class Permission(StrEnum):
    ORDERS_CREATE = "orders:create"
    ORDERS_READ_OWN = "orders:read_own"
    ORDERS_READ_ALL = "orders:read_all"
    ALLOCATIONS_WRITE = "allocations:write"
    SHIPMENTS_WRITE = "shipments:write"
    EVENTS_WRITE = "events:write"
    STOCK_READ = "stock:read"
    ACCOUNTS_READ = "accounts:read"


ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "buyer": frozenset({Permission.ORDERS_CREATE, Permission.ORDERS_READ_OWN}),
    "warehouse_operator": frozenset(
        {
            Permission.ORDERS_READ_ALL,
            Permission.ALLOCATIONS_WRITE,
            Permission.SHIPMENTS_WRITE,
            Permission.EVENTS_WRITE,
            Permission.STOCK_READ,
        }
    ),
    "test_admin": frozenset(Permission),
}

TOKEN_LOOKUP_SQL = """
SELECT a.id, a.role, a.display_name
FROM api_tokens t JOIN accounts a ON a.id = t.account_id
WHERE t.token_sha256 = %s AND t.expires_at > now() AND a.active
"""


@dataclass(frozen=True)
class Principal:
    account_id: str
    role: str
    display_name: str

    @property
    def permissions(self) -> frozenset[Permission]:
        return ROLE_PERMISSIONS.get(self.role, frozenset())

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions

    def require(self, permission: Permission) -> None:
        if not self.has(permission):
            raise ApiError(403, "FORBIDDEN", "the account's role does not allow this operation")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def authenticate(conn: psycopg.Connection[DictRow], token: str | None) -> Principal:
    """Resolve a bearer token (already stripped of its scheme) to the calling synthetic account."""
    if not token or len(token) > 256:
        raise ApiError(401, "UNAUTHENTICATED", "a bearer token is required")
    row = conn.execute(TOKEN_LOOKUP_SQL, (token_digest(token),)).fetchone()
    if row is None:
        raise ApiError(401, "UNAUTHENTICATED", "the token is unknown or expired")
    return Principal(account_id=row["id"], role=row["role"], display_name=row["display_name"])
