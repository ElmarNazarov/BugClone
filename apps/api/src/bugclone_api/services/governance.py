# SPDX-License-Identifier: Apache-2.0
"""Per-project data governance (FP-32, FT-23, §9.3).

* ``policy_of``: the project's :class:`DataGovernancePolicy` (defaults when the project policy has none).
* Secret scanning: ``secret_kinds`` picks the credential findings (``SECRET_FINDING_KINDS``) of a privacy scan;
  uploads act on them through ``secret_upload_action`` (see ``services.artifacts``).
* Download approval: artifacts whose classification is listed in ``download_approval_classifications`` are
  downloaded only with a single-use ``DOWNLOAD_ARTIFACT`` approval bound to the artifact id, its content hash
  and the requesting principal. Capsule archives keep their own ``EXPORT_CAPSULE`` gate instead.
* Masked views: ``masked_view`` renders a JSON (fixture or generic JSON) or UTF-8 text artifact as the
  caller's project role may see it. Values above the role's ``max_visible_level`` are replaced by a mask
  that never contains a hash or other derivative of the value; ``secret`` values are masked for every role;
  callers without ``artifact:restricted-read`` see only ``public`` values of restricted artifacts.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Approval, Artifact, Project
from bugclone_api.errors import PayloadTooLargeError, UnsupportedMediaError
from bugclone_api.ports import Ports
from bugclone_api.services import access, approvals
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ArtifactRole,
    DataClassification,
    FieldLevel,
    Role,
    Scope,
)
from bugclone_domain.errors import (
    ApprovalRequiredError,
    ForbiddenError,
    InvalidStateTransition,
)
from bugclone_domain.models.api import MaskedArtifactViewOut, MaskedFieldOut
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.policy import (
    SECRET_FINDING_KINDS,
    DataGovernancePolicy,
    MaskStyle,
    ProjectPolicy,
)

#: Largest artifact rendered as a masked view (bigger ones are downloaded with the usual approvals).
MASKED_VIEW_MAX_BYTES = 8 * 1024 * 1024
#: Items kept per JSON array / fixture table in a masked view (``truncated`` reports the cut).
MASKED_VIEW_MAX_ITEMS = 2000
_MAX_DEPTH = 64
#: Pseudo column of a free-text artifact (the whole text is one value at ``default_field_level``).
TEXT_COLUMN = "$text"
_JSON_MEDIA = ("application/json", "application/har+json", "application/x-ndjson")


def policy_of(project: Project) -> DataGovernancePolicy:
    return ProjectPolicy.model_validate(project.policy).data_governance or DataGovernancePolicy()


def secret_kinds(kinds: Iterable[str]) -> list[str]:
    """Credential finding kinds among ``kinds`` (sorted, unique)."""
    return sorted({kind for kind in kinds if kind in SECRET_FINDING_KINDS})


# ============================================================================== download approval
def needs_download_approval(project: Project, artifact: Artifact) -> bool:
    if artifact.role == ArtifactRole.CAPSULE:
        return False  # gated by the capsule's EXPORT_CAPSULE approval
    return bool(policy_of(project).requires_download_approval(artifact.classification))


def download_scope(artifact: Artifact, principal_id: str) -> ApprovalScope:
    return ApprovalScope(
        approval_type=ApprovalType.DOWNLOAD_ARTIFACT,
        project_id=artifact.project_id,
        spec_hash=f"sha256:{artifact.sha256}",
        action="download_artifact",
        materials=[artifact.id],
        destinations=[f"principal:{principal_id}"],
        expected_effect=f"one download of a {artifact.classification.value} artifact by the requesting principal",
    )


async def download_approval(
    session: AsyncSession, artifact: Artifact, principal_id: str, *, ttl_seconds: int
) -> tuple[Approval, bool]:
    """The live (pending or approved) approval for this download, requesting one if none exists.

    Returns ``(approval, created)``; the caller commits a newly requested approval before refusing the link.
    """
    scope = download_scope(artifact, principal_id)
    existing = await approvals.find_reusable(
        session,
        project_id=artifact.project_id,
        scope_hash=scope.scope_hash(),
        approval_type=ApprovalType.DOWNLOAD_ARTIFACT,
    )
    if existing is not None:
        return existing, False
    approval = await approvals.request(
        session,
        scope=scope,
        requested_by=principal_id,
        ttl_seconds=ttl_seconds,
        reason=f"download of a {artifact.classification.value} artifact ({artifact.role.value})",
    )
    return approval, True


async def consume_download_approval(session: AsyncSession, artifact: Artifact, principal_id: str) -> Approval:
    """Consume the approved single-use approval of this download (raises APPROVAL_REQUIRED otherwise)."""
    scope = download_scope(artifact, principal_id)
    approval = await approvals.find_reusable(
        session,
        project_id=artifact.project_id,
        scope_hash=scope.scope_hash(),
        approval_type=ApprovalType.DOWNLOAD_ARTIFACT,
    )
    if approval is None:
        raise ForbiddenError("download approval is no longer available; request a new download link")
    if approvals.effective_status(approval) != ApprovalStatus.APPROVED:
        raise ApprovalRequiredError("download requires an approved DOWNLOAD_ARTIFACT approval", approval_id=approval.id)
    return await approvals.validate_and_consume(
        session, approval_id=approval.id, scope=scope, approval_type=ApprovalType.DOWNLOAD_ARTIFACT
    )


# ============================================================================== masked views
def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "array"
    return "object"


_DROP = object()


@dataclass
class _Masker:
    policy: DataGovernancePolicy
    max_level: FieldLevel
    mask: MaskStyle
    masked: dict[tuple[str, str], list[Any]] = field(default_factory=dict)
    truncated: bool = False

    def visible(self, level: FieldLevel) -> bool:
        return bool(level != FieldLevel.SECRET and level.rank <= self.max_level.rank)

    def explicit(self, table: str, column: str) -> FieldLevel | None:
        levels = [c.level for c in self.policy.field_classifications if c.matches(None, table, column)]
        return max(levels, key=lambda level: level.rank) if levels else None

    def masked_value(self, table: str, column: str, level: FieldLevel, value: Any) -> Any:
        entry = self.masked.setdefault((table, column), [level, 0])
        entry[1] += 1
        if self.mask == "drop":
            return _DROP
        if self.mask == "type_only":
            return f"<{_type_name(value)}>"
        return f"[MASKED:{level.value}]"

    def leaf(self, table: str, column: str, value: Any) -> Any:
        level = self.explicit(table, column) or self.policy.default_field_level
        return value if self.visible(level) else self.masked_value(table, column, level, value)

    def walk(self, value: Any, table: str, column: str, depth: int = 0) -> Any:
        """Generic JSON: keys are columns of the wildcard table ``*``; containers are structure, not values."""
        if depth > _MAX_DEPTH:
            self.truncated = True
            return self.masked_value(table, column, FieldLevel.SECRET, value)
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for key, item in value.items():
                name = str(key)
                level = self.explicit(table, name)
                if level is not None and not self.visible(level):
                    masked = self.masked_value(table, name, level, item)
                else:
                    masked = self.walk(item, table, name, depth + 1)
                if masked is not _DROP:
                    out[name] = masked
            return out
        if isinstance(value, list):
            if len(value) > MASKED_VIEW_MAX_ITEMS:
                self.truncated = True
            items = [self.walk(item, table, column, depth + 1) for item in value[:MASKED_VIEW_MAX_ITEMS]]
            return [item for item in items if item is not _DROP]
        return self.leaf(table, column, value)

    def fixture(self, document: dict[str, Any]) -> dict[str, Any]:
        """``bugclone.fixture.v1``-shaped data: ``tables`` -> rows -> columns, classified per table."""
        out = {key: value for key, value in document.items() if key != "tables"}
        tables: dict[str, list[dict[str, Any]]] = {}
        for table, rows in document["tables"].items():
            name = str(table)
            if len(rows) > MASKED_VIEW_MAX_ITEMS:
                self.truncated = True
            kept: list[dict[str, Any]] = []
            for row in rows[:MASKED_VIEW_MAX_ITEMS]:
                masked_row: dict[str, Any] = {}
                for column, value in row.items():
                    masked = self.leaf(name, str(column), value)
                    if masked is not _DROP:
                        masked_row[str(column)] = masked
                kept.append(masked_row)
            tables[name] = kept
        out["tables"] = tables
        return out

    def fields(self) -> list[MaskedFieldOut]:
        return [
            MaskedFieldOut(table=table, column=column, level=entry[0], values_masked=entry[1])
            for (table, column), entry in sorted(self.masked.items())
        ]


def _is_fixture(document: Any) -> bool:
    if not isinstance(document, dict) or not isinstance(document.get("tables"), dict):
        return False
    return all(
        isinstance(rows, list) and all(isinstance(row, dict) for row in rows) for rows in document["tables"].values()
    )


def _parse_json(raw: bytes, media_type: str) -> tuple[bool, Any]:
    if media_type.startswith("application/x-ndjson"):
        try:
            return True, [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        except (UnicodeDecodeError, ValueError, RecursionError):
            return False, None
    try:
        return True, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False, None


async def masked_view(
    session: AsyncSession, *, artifact: Artifact, project_access: access.ProjectAccess, ports: Ports
) -> MaskedArtifactViewOut:
    from bugclone_api.services import artifacts as artifact_service  # artifacts imports this module

    if artifact.classification == DataClassification.SECRET_REF:
        raise ForbiddenError("secret references have no viewable content")
    if artifact.status not in artifact_service.READABLE_STATUSES:
        raise InvalidStateTransition(
            f"artifact is {artifact.status}; content is not available", details={"status": artifact.status.value}
        )
    if artifact.bytes > MASKED_VIEW_MAX_BYTES:
        raise PayloadTooLargeError(
            "artifact is too large for a masked view",
            details={"limit_bytes": MASKED_VIEW_MAX_BYTES, "size_bytes": artifact.bytes},
        )
    policy = policy_of(project_access.project)
    role: Role | None = project_access.role
    view = policy.view_for(role)
    max_level = FieldLevel(view.max_visible_level)
    notes: list[str] = []
    if artifact.classification in access.RESTRICTED_CLASSIFICATIONS and not project_access.has(
        Scope.ARTIFACT_RESTRICTED_READ
    ):
        max_level = FieldLevel.PUBLIC
        notes.append("restricted artifact without artifact:restricted-read: only public values are shown")
    store = artifact_service.require_store(ports)
    raw = await store.read_bytes(artifact_service.to_ref(artifact))
    masker = _Masker(policy=policy, max_level=max_level, mask=view.mask)
    media_type = artifact.media_type.lower()
    is_json = media_type.startswith(_JSON_MEDIA) or media_type.endswith("+json")
    parsed, document = _parse_json(raw, media_type)
    content: Any
    if parsed and (is_json or isinstance(document, dict | list)):
        if _is_fixture(document):
            content = masker.fixture(document)
            notes.append("fixture tables: columns use the project's field classifications")
        else:
            content = masker.walk(document, "*", "$")
            notes.append("JSON: keys are matched against field classifications of table '*'")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UnsupportedMediaError(
                "masked views are available for JSON and UTF-8 text artifacts",
                details={"media_type": artifact.media_type},
            ) from exc
        level = masker.explicit("*", TEXT_COLUMN) or policy.default_field_level
        if masker.visible(level):
            content, redactions = ports.redact_text(text)
            notes.append(f"text evidence: {redactions} detected secret/personal value(s) redacted")
        else:
            masked = masker.masked_value("*", TEXT_COLUMN, level, text)
            content = None if masked is _DROP else masked
    return MaskedArtifactViewOut(
        artifact_id=artifact.id,
        project_id=artifact.project_id,
        role=role,
        max_visible_level=max_level,
        mask=view.mask,
        content=content,
        masked_fields=masker.fields(),
        truncated=masker.truncated,
        notes=notes,
    )
