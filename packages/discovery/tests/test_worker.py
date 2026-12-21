# SPDX-License-Identifier: Apache-2.0
"""Worker helpers: snapshot extraction jail, invariant selection and the handler map (BD-10/19/24, DT-02/07)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any

import pytest

from bugclone_discovery.appmodel import LoadedApp
from bugclone_discovery.worker import (
    CONTROL_EVENT,
    REPRODUCE_EVENT,
    START_EVENT,
    effective_invariants,
    extract_snapshot,
    handlers,
)
from bugclone_domain.enums import InvariantProvenance, InvariantReviewStatus
from bugclone_domain.errors import ValidationFailedError

MANIFEST = b"name: tiny\n"


def _tar(entries: list[tuple[str, bytes | None, str]]) -> bytes:
    """``(name, data, kind)`` with kind file | dir | symlink."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            else:
                payload = data or b""
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


@pytest.mark.req("BD-24", "DT-02")
@pytest.mark.security
@pytest.mark.parametrize("name", ["../escape.txt", "/abs/file.txt", "a/../../escape.txt", "C:/windows/x.txt"])
def test_snapshot_extraction_rejects_paths_outside_the_jail(tmp_path: Path, name: str) -> None:
    data = _tar([("bugclone.app.yaml", MANIFEST, "file"), (name, b"x", "file")])
    with pytest.raises(ValidationFailedError):
        extract_snapshot(data, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.req("BD-24", "DT-02")
@pytest.mark.security
def test_snapshot_extraction_skips_links_and_finds_a_nested_manifest(tmp_path: Path) -> None:
    data = _tar(
        [
            ("repo", None, "dir"),
            ("repo/bugclone.app.yaml", MANIFEST, "file"),
            ("repo/app/main.py", b"print('synthetic')\n", "file"),
            ("repo/link", None, "symlink"),
        ]
    )
    root = extract_snapshot(data, tmp_path / "out")
    assert root == (tmp_path / "out" / "repo").resolve()
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "print('synthetic')\n"
    assert not (root / "link").exists()


@pytest.mark.req("BD-24")
def test_snapshot_without_manifest_or_tar_is_a_validation_error(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailedError) as missing:
        extract_snapshot(_tar([("README.md", b"x", "file")]), tmp_path / "a")
    assert "remediation" in (missing.value.details or {})
    with pytest.raises(ValidationFailedError):
        extract_snapshot(b"not a tar archive at all", tmp_path / "b")


@pytest.mark.req("BD-10", "DT-07")
def test_effective_invariants_respect_provenance_registry_and_selection(warehouse_app: LoadedApp) -> None:
    declared = list(warehouse_app.declared_invariants)
    by_id = {s.invariant_id: s for s in declared}
    ai = by_id["allocation-lte-order-v1"].model_copy(
        update={"invariant_id": "ai-guess", "provenance": InvariantProvenance.AI_PROPOSED}
    )
    merged = {s.invariant_id: s for s in effective_invariants([*declared, ai], [])}
    assert merged["ai-guess"].review_status == InvariantReviewStatus.PROPOSED
    assert merged["shipped-lte-order-v1"].review_status == InvariantReviewStatus.APPROVED
    approved_ai = ai.model_copy(update={"review_status": InvariantReviewStatus.APPROVED, "version": 2})
    merged = {s.invariant_id: s for s in effective_invariants([*declared, ai], [approved_ai])}
    assert merged["ai-guess"].version == 2
    assert merged["ai-guess"].review_status == InvariantReviewStatus.APPROVED
    selected = effective_invariants(declared, [], ["shipped-lte-order-v1"])
    assert [s.invariant_id for s in selected] == ["shipped-lte-order-v1"]
    with pytest.raises(ValidationFailedError) as unknown:
        effective_invariants(declared, [], ["no-such-rule"])
    assert unknown.value.details["missing"] == ["no-such-rule"]


class _Ctx:
    settings: Any = None
    database: Any = None
    home = Path(".")
    executor_id = "bctest-discovery"
    artifacts: Any = None

    def runner_factory(self) -> Any:
        raise AssertionError("not used")

    async def activity(self, run_id: str | None, logical_key: str, fn: Any, *, scope: str | None = None) -> Any:
        return await fn()


@pytest.mark.req("BD-20")
async def test_handlers_cover_the_discovery_events() -> None:
    table = handlers(_Ctx())
    assert set(table) == {START_EVENT, CONTROL_EVENT, REPRODUCE_EVENT}
    for event in (START_EVENT, CONTROL_EVENT, REPRODUCE_EVENT):
        with pytest.raises(ValidationFailedError):
            await table[event]({})


@pytest.mark.req("BD-19")
async def test_start_event_for_a_deleted_campaign_is_ignored() -> None:
    from contextlib import asynccontextmanager

    class _Session:
        async def execute(self, *args: Any, **kwargs: Any) -> Any:
            class _Result:
                def scalar_one_or_none(self) -> None:
                    return None

            return _Result()

    class _Database:
        @asynccontextmanager
        async def transaction(self) -> Any:
            yield _Session()

    ctx = _Ctx()
    ctx.database = _Database()
    await handlers(ctx)[START_EVENT]({"campaign_id": "gone"})
