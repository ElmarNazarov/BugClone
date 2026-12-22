# SPDX-License-Identifier: Apache-2.0
"""scripts/dev/export_capsule_variant.py: the export approval asked at download time (Master §17, FR-48)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from bugclone_domain.enums import ApprovalStatus, CapsuleVariant, CapsuleVerificationState, ExportGate
from bugclone_sdk.errors import ApprovalRequired

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "export_capsule_variant.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_capsule_variant_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeClient:
    """A capsule that is built at once; its download asks for the EXPORT_CAPSULE approval first."""

    def __init__(self, approvals_needed: int) -> None:
        self.approvals_needed = approvals_needed
        self.decided: list[str] = []
        self.downloads = 0

    async def request_capsule(self, run_id: str, *, variant: CapsuleVariant, idempotency_key: str) -> Any:
        return SimpleNamespace(
            id="cap-1",
            artifact_id="art-1",
            variant=variant,
            manifest_hash="sha256:" + "1" * 64,
            revoked=False,
            verification_state=CapsuleVerificationState.VERIFIED,
            export_gate=ExportGate.PASSED,
            pending_approval_id=None,
        )

    async def download_artifact_to(self, artifact_id: str, out: Path, *, overwrite: bool) -> None:
        self.downloads += 1
        if len(self.decided) < self.approvals_needed:
            raise ApprovalRequired(
                "capsule export requires an approved EXPORT_CAPSULE approval", details={"approval_id": "apr-export"}
            )
        await asyncio.to_thread(out.write_bytes, b"PK synthetic")

    async def get_approval(self, approval_id: str) -> Any:
        status = ApprovalStatus.APPROVED if approval_id in self.decided else ApprovalStatus.PENDING
        scope = SimpleNamespace(action="export_capsule", spec_hash="sha256:" + "2" * 64)
        approval_type = SimpleNamespace(value="EXPORT_CAPSULE")
        return SimpleNamespace(
            id=approval_id, approval_type=approval_type, scope=scope, scope_hash="sha256:" + "3" * 64, status=status
        )

    async def decide_approval(self, approval_id: str, decision: Any) -> None:
        self.decided.append(approval_id)


SUMMARY = {"project_id": "prj-1", "run_id": "run-1"}


@pytest.mark.req("FR-48", "T-21")
def test_the_download_approval_is_decided_with_yes_and_the_download_retried(tmp_path: Path) -> None:
    script = _script()
    client = FakeClient(approvals_needed=1)
    out = tmp_path / "capsule.bcz"
    result = asyncio.run(script.export(client, SUMMARY, CapsuleVariant.SOURCE_REFERENCE, out, yes=True, budget_s=5))
    assert client.decided == ["apr-export"] and client.downloads == 2
    assert result["capsule_id"] == "cap-1" and out.read_bytes() == b"PK synthetic"


@pytest.mark.req("FR-48", "T-21")
def test_without_yes_the_download_approval_blocks(tmp_path: Path) -> None:
    script = _script()
    client = FakeClient(approvals_needed=1)
    with pytest.raises(script.ExportError) as caught:
        asyncio.run(
            script.export(client, SUMMARY, CapsuleVariant.SOURCE_REFERENCE, tmp_path / "c.bcz", yes=False, budget_s=5)
        )
    assert caught.value.code == script.EXIT_BLOCKED and client.decided == []
