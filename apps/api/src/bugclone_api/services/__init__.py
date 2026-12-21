# SPDX-License-Identifier: Apache-2.0
"""Transactional service layer shared by API routes and trusted workers (guide §6).

Every function takes an ``AsyncSession`` and never commits: the caller owns the transaction, so a route
or a worker can combine several service calls (e.g. run + outbox message, T-28) atomically.
Importing this package does not import FastAPI.
"""

from bugclone_api.services import (
    access,
    activities,
    analysis,
    approvals,
    artifacts,
    audit,
    capsules,
    cases,
    deletion,
    effects,
    outbox,
    projects,
    runs,
    sources,
    tokens,
    workers,
)

__all__ = [
    "access",
    "activities",
    "analysis",
    "approvals",
    "artifacts",
    "audit",
    "capsules",
    "cases",
    "deletion",
    "effects",
    "outbox",
    "projects",
    "runs",
    "sources",
    "tokens",
    "workers",
]
