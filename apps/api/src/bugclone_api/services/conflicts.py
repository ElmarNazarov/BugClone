# SPDX-License-Identifier: Apache-2.0
"""Evidence conflicts of a case and their human resolutions (FT-06; contracts 0.11 §4).

The analysis worker returns ``AnalysisResult.conflicts``; :func:`analysis.record_result` stores them on the
analysis row. Results written before 0.11 only carry ``CONFLICT`` observations, which are decoded here with
the domain model. A person resolves a conflict with
``POST /cases/{case_id}/conflicts/{conflict_id}/resolution``: the decision is stored as the ``REPORTED``
observation ``bugclone_analysis.conflict_resolution`` builds, so the next analysis sees it and stops
blocking on that conflict. A resolution never sets a verdict (Constitution I).
"""

from __future__ import annotations

import importlib
from datetime import datetime
from types import ModuleType
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Analysis, Case, Observation
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.ports import TextRedactor
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.enums import CaseState, FactKind
from bugclone_domain.errors import BackendUnavailableError, ConflictError, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import ConflictResolutionCreate, ConflictResolutionOut
from bugclone_domain.models.evidence import AnalysisResult, ConflictResolution, EvidenceConflict

#: Observation ``data.kind`` values written by ``bugclone_analysis`` (``evidence.CONFLICT_KIND`` /
#: ``evidence.RESOLUTION_KIND``); read here without importing the analysis package.
CONFLICT_KIND = "evidence_conflict"
RESOLUTION_KIND = "evidence_conflict_resolution"
MAX_NOTE = 500


def analysis_conflicts_module() -> ModuleType:
    """Lazy import of ``bugclone_analysis.conflicts`` (the resolution format's single source of truth)."""
    try:
        return importlib.import_module("bugclone_analysis.conflicts")
    except ImportError as exc:
        raise BackendUnavailableError(
            "the analysis package is not installed in the API environment",
            details={"remediation": "install bugclone-analysis next to bugclone-api (uv sync --all-packages)"},
        ) from exc


def encode(conflicts: list[EvidenceConflict]) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json") for c in conflicts]


def _decode(rows: list[Any]) -> list[EvidenceConflict]:
    out: list[EvidenceConflict] = []
    for raw in rows:
        try:
            out.append(EvidenceConflict.model_validate(raw))
        except ValidationError:
            continue  # a malformed stored record is skipped, never invented
    return out


def from_result(result: AnalysisResult) -> list[EvidenceConflict]:
    """Conflicts of a worker result: the typed field, else (pre-0.11 producers) the ``CONFLICT`` observations."""
    if result.conflicts:
        return list(result.conflicts)
    by_fingerprint: dict[str, EvidenceConflict] = {}
    for obs in result.observations:
        if obs.fact_kind is FactKind.CONFLICT and obs.data.get("kind") == CONFLICT_KIND:
            decoded = _decode([obs.data.get("conflict") or {}])
            if decoded:
                by_fingerprint.setdefault(decoded[0].fingerprint, decoded[0])
    return list(by_fingerprint.values())


def from_observations(observations: list[Observation]) -> list[EvidenceConflict]:
    """Conflicts recorded as ``CONFLICT`` observations (results written before contracts 0.11); the latest
    record of each fingerprint wins."""
    by_fingerprint: dict[str, EvidenceConflict] = {}
    for row in sorted(observations, key=lambda o: o.id):
        data = row.data or {}
        if row.fact_kind is not FactKind.CONFLICT or data.get("kind") != CONFLICT_KIND:
            continue
        decoded = _decode([data.get("conflict") or {}])
        if decoded:
            by_fingerprint[decoded[0].fingerprint] = decoded[0]
    return list(by_fingerprint.values())


def _resolutions(observations: list[Observation]) -> dict[str, Observation]:
    latest: dict[str, Observation] = {}
    for row in sorted(observations, key=lambda o: o.id):
        data = row.data or {}
        if data.get("kind") == RESOLUTION_KIND and isinstance(data.get("fingerprint"), str):
            latest[data["fingerprint"]] = row
    return latest


def _resolution_view(row: Observation) -> ConflictResolution:
    data = row.data or {}
    trusted = data.get("trusted")
    return ConflictResolution(
        observation_id=row.id,
        trusted=trusted if trusted in ("visual", "machine", "reported", "both") else None,
        author=str(data["author"])[:200] if data.get("author") else None,
        note=str(data.get("note") or "")[:MAX_NOTE],
        conflict_id=str(data["conflict_id"]) if data.get("conflict_id") else None,
        created_at=row.created_at,
    )


def current(analysis: Analysis | None, observations: list[Observation]) -> list[EvidenceConflict]:
    """The case's conflicts as of now: the latest analysis' conflicts, with resolutions recorded since then
    applied (resolved, not blocking, ``confidence_impact`` ``none``)."""
    if analysis is not None and analysis.conflicts is not None:
        conflicts = _decode(list(analysis.conflicts))
    else:
        conflicts = from_observations(observations)
    resolutions = _resolutions(observations)
    out: list[EvidenceConflict] = []
    for conflict in conflicts:
        row = resolutions.get(conflict.fingerprint)
        if row is not None:
            conflict = conflict.model_copy(
                update={
                    "resolved": True,
                    "blocking": False,
                    "resolution": _resolution_view(row),
                    "confidence_impact": "none",
                }
            )
        out.append(conflict)
    return out


def resolution_out(case_id: str, row: Observation) -> ConflictResolutionOut:
    data = row.data or {}
    created_at: datetime = row.created_at
    return ConflictResolutionOut(
        id=row.id,
        case_id=case_id,
        conflict_id=str(data.get("conflict_id") or ""),
        fingerprint=data.get("fingerprint"),
        trusted=data["trusted"],
        note=str(data.get("note") or ""),
        author=str(data.get("author") or ""),
        created_at=created_at,
    )


async def _case_observations(session: AsyncSession, case_id: str) -> list[Observation]:
    return list(
        (await session.execute(select(Observation).where(Observation.case_id == case_id).order_by(Observation.id)))
        .scalars()
        .all()
    )


async def resolve(
    session: AsyncSession,
    *,
    case: Case,
    analysis: Analysis | None,
    conflict_id: str,
    body: ConflictResolutionCreate,
    author: str,
    redactor: TextRedactor,
) -> tuple[ConflictResolutionOut, bool]:
    """Record a human resolution of ``conflict_id``; ``(out, created)``. Idempotent per case + key. The note
    goes through the deployment's privacy redactor before it is stored."""
    if case.state in (CaseState.DELETING, CaseState.DELETED):
        raise ConflictError(f"case is {case.state.value}")
    observations = await _case_observations(session, case.id)
    note = sanitize_text(redactor(body.note)[0], max_len=MAX_NOTE) if body.note else ""
    for row in observations:
        data = row.data or {}
        if data.get("kind") == RESOLUTION_KIND and data.get("idempotency_key") == body.idempotency_key:
            same = (data.get("conflict_id"), data.get("trusted"), data.get("note") or "") == (
                conflict_id,
                body.trusted,
                note,
            )
            if not same:
                raise IdempotencyConflictError(
                    "idempotency key was already used for a different conflict resolution",
                    details={"resolution_id": row.id},
                )
            return resolution_out(case.id, row), False
    conflict = next((c for c in current(analysis, observations) if c.id == conflict_id), None)
    if conflict is None:
        raise NotFoundError("conflict not found", details={"conflict_id": conflict_id})
    stamp = utcnow()
    observation = analysis_conflicts_module().conflict_resolution(
        case_id=case.id,
        conflict=conflict,
        trusted=body.trusted,
        author=author,
        note=note,
        resolution_id=new_id(),
        created_at=stamp,
    )
    row = Observation(
        id=observation.id,
        case_id=case.id,
        run_id=None,
        source_artifact_id=None,
        locator=None,
        fact_kind=observation.fact_kind,
        text_sanitized=sanitize_text(observation.text_sanitized, max_len=4000),
        confidence_class=observation.confidence_class,
        extractor=observation.extractor[:100],
        data={**observation.data, "idempotency_key": body.idempotency_key},
        created_at=stamp,
    )
    session.add(row)
    await session.flush()
    return resolution_out(case.id, row), True
