"""Shared command helpers: project references, spec files, pagination, role inference."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from bugclone_cli.state import fail
from bugclone_domain.enums import ArtifactRole, DataMode, ExitCode, RunProfile
from bugclone_domain.models.api import Page, ProjectOut
from bugclone_sdk import BugCloneClient, NotFound
from bugclone_sdk.models import PageLike

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)

MAX_SPEC_BYTES = 4 * 1024 * 1024

_ROLE_BY_SUFFIX = {
    ".png": ArtifactRole.SCREENSHOT,
    ".jpg": ArtifactRole.SCREENSHOT,
    ".jpeg": ArtifactRole.SCREENSHOT,
    ".webp": ArtifactRole.SCREENSHOT,
    ".mp4": ArtifactRole.VIDEO,
    ".webm": ArtifactRole.VIDEO,
    ".mov": ArtifactRole.VIDEO,
    ".har": ArtifactRole.HAR,
    ".log": ArtifactRole.LOG,
    ".pdf": ArtifactRole.PDF,
    ".md": ArtifactRole.REPORT_TEXT,
    ".txt": ArtifactRole.REPORT_TEXT,
    ".patch": ArtifactRole.PATCH,
    ".diff": ArtifactRole.PATCH,
    ".bcz": ArtifactRole.CAPSULE,
}


def infer_role(path: Path, explicit: str | None) -> ArtifactRole:
    if explicit:
        try:
            return ArtifactRole(explicit.strip().lower().replace("-", "_"))
        except ValueError:
            choices = ", ".join(r.value for r in ArtifactRole)
            fail(f"unknown artifact role {explicit!r}; choose one of: {choices}", exit_code=ExitCode.INFRA_OR_CONFIG)
    name = path.name.lower()
    if name.endswith(".trace.zip"):
        return ArtifactRole.PLAYWRIGHT_TRACE
    if name.endswith((".openapi.json", ".openapi.yaml", "openapi.json", "openapi.yaml")):
        return ArtifactRole.OPENAPI
    return _ROLE_BY_SUFFIX.get(path.suffix.lower(), ArtifactRole.OTHER)


def parse_enum[E](enum_type: type[E], value: str | None, label: str) -> E | None:
    if value is None:
        return None
    normalized = value.strip().lower().replace("-", "_")
    for member in enum_type:  # type: ignore[attr-defined]
        if str(member.value).lower() == normalized:
            return member  # type: ignore[no-any-return]
    choices = ", ".join(str(m.value).replace("_", "-") for m in enum_type)  # type: ignore[attr-defined]
    fail(f"unknown {label} {value!r}; choose one of: {choices}", exit_code=ExitCode.INFRA_OR_CONFIG)


def parse_data_mode(value: str | None) -> DataMode | None:
    return parse_enum(DataMode, value, "data mode")


def parse_run_profile(value: str | None) -> RunProfile | None:
    return parse_enum(RunProfile, value, "run profile")


def load_document(path: Path) -> Any:
    """Read a YAML or JSON spec file (size-capped; YAML aliases are not expanded into objects)."""
    try:
        size = path.stat().st_size
    except OSError:
        fail(f"cannot read {path}", exit_code=ExitCode.INFRA_OR_CONFIG)
    if size > MAX_SPEC_BYTES:
        fail(f"{path} is larger than {MAX_SPEC_BYTES} bytes", exit_code=ExitCode.INFRA_OR_CONFIG)
    text = path.read_text(encoding="utf-8")
    try:
        if path.suffix.lower() == ".json":
            return json.loads(text)
        return yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as exc:
        fail(
            f"{path} is not valid {path.suffix.lstrip('.') or 'YAML'}: {type(exc).__name__}",
            exit_code=ExitCode.INFRA_OR_CONFIG,
        )


def load_model[M: BaseModel](model: type[M], path: Path) -> M:
    data = load_document(path)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False)[:5]
        )
        fail(f"{path} does not match {model.__name__}: {problems}", exit_code=ExitCode.INFRA_OR_CONFIG)


async def resolve_project(client: BugCloneClient, ref: str) -> ProjectOut:
    """Accept a project id, slug or name (``--project demo``)."""
    try:
        return await client.get_project(ref)
    except NotFound:
        pass
    matches = [p async for p in client.paginate(client.list_projects, limit=100) if ref in (p.slug, p.name)]
    if not matches:
        fail(f"project {ref!r} not found", exit_code=ExitCode.INFRA_OR_CONFIG, remediation="bugclone project list")
    if len(matches) > 1:
        fail(f"project name {ref!r} is ambiguous; use the id or slug", exit_code=ExitCode.INFRA_OR_CONFIG)
    return matches[0]


async def collect_page[T](
    fetch: Callable[..., Awaitable[PageLike[T]]],
    *args: Any,
    all_items: bool,
    limit: int | None,
    cursor: str | None,
    page_size: int = 100,
    **kw: Any,
) -> Page[T]:
    """One page, or every page merged when ``--all`` (``Page`` and ``ListPage`` results alike).

    The result is always a ``Page`` so ``--json`` prints ``{"items": [...], "next_cursor": ...}``.
    """
    if not all_items:
        page = await fetch(*args, limit=limit, cursor=cursor, **kw)
        return Page[Any](items=list(page.items), next_cursor=page.next_cursor)
    items: list[T] = []
    next_cursor = cursor
    seen: set[str] = set()
    while True:
        page = await fetch(*args, limit=limit or page_size, cursor=next_cursor, **kw)
        items.extend(page.items)
        if not page.next_cursor or page.next_cursor in seen:
            return Page[Any](items=items, next_cursor=None)
        seen.add(page.next_cursor)
        next_cursor = page.next_cursor
