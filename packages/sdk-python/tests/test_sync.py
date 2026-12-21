# SPDX-License-Identifier: Apache-2.0
"""BugCloneSyncClient parity with the async client and generator drift check."""

from __future__ import annotations

import importlib.util
import inspect
import sys
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
import respx

from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk import ApprovalRequired, BugCloneClient, BugCloneSyncClient, RetryPolicy

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"
NOW = "2026-12-20T00:00:00Z"
TOOL = Path(__file__).resolve().parents[1] / "tools" / "generate_sync.py"


def _async_public() -> dict[str, inspect.Signature]:
    out = {}
    for name, member in inspect.getmembers(BugCloneClient, inspect.isfunction):
        if not name.startswith("_") and name not in {"paginate", "aclose"}:
            out[name] = inspect.signature(member)
    return out


@pytest.mark.req("FR-40", "FT-19")
def test_sync_client_mirrors_every_async_method_signature() -> None:
    for name, signature in _async_public().items():
        sync_member = getattr(BugCloneSyncClient, name, None)
        assert sync_member is not None, name
        sync_sig = inspect.signature(sync_member)
        assert list(sync_sig.parameters) == list(signature.parameters), name
        for param in signature.parameters.values():
            assert sync_sig.parameters[param.name].default == param.default, (name, param.name)
            assert sync_sig.parameters[param.name].kind == param.kind, (name, param.name)


@pytest.mark.req("FR-40")
def test_generated_sync_module_is_up_to_date() -> None:
    spec = importlib.util.spec_from_file_location("bugclone_generate_sync", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        assert module.main(["--check"]) == 0, "run: uv run python packages/sdk-python/tools/generate_sync.py"
    finally:
        sys.modules.pop(spec.name, None)


@pytest.mark.req("FR-40", "FT-19")
def test_sync_client_calls_and_raises_typed_errors(payloads: Any) -> None:
    with respx.mock, BugCloneSyncClient(BASE, "t") as client:
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json=payloads.run))
        respx.post(f"{API}/runs/r1/capsules").mock(
            return_value=httpx.Response(
                403, json={"error": {"code": "APPROVAL_REQUIRED", "message": "x", "details": {"approval_id": "ap1"}}}
            )
        )
        assert client.get_run("r1").id == "r1"
        with pytest.raises(ApprovalRequired) as info:
            client.request_capsule("r1")
    assert info.value.approval_id == "ap1"


@pytest.mark.req("FR-40", "NFR-04")
def test_sync_client_iterates_events_and_pages(payloads: Any) -> None:
    body = "".join(
        f'id: {i}\ndata: {{"run_id": "r1", "seq": {i}, "event_type": "{t}", "occurred_at": "{NOW}"}}\n\n'
        for i, t in ((1, "stage_started"), (2, "run_terminal"))
    ).encode()
    c2 = {**payloads.case, "id": "c2"}
    with respx.mock, BugCloneSyncClient(BASE, "t") as client:
        respx.get(f"{API}/runs/r1/events").mock(
            return_value=httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        )
        respx.get(f"{API}/projects/p1/cases").mock(
            side_effect=[
                httpx.Response(200, json=payloads.page(payloads.case, next_cursor="n")),
                httpx.Response(200, json=payloads.page(c2)),
            ]
        )
        assert [e.seq for e in client.events("r1")] == [1, 2]
        assert [c.id for c in client.paginate(client.list_cases, "p1")] == ["c1", "c2"]


@pytest.mark.req("FR-40")
def test_sync_iterator_can_be_abandoned_early() -> None:
    body = "".join(
        f'id: {i}\ndata: {{"run_id": "r1", "seq": {i}, "event_type": "stage_progress", "occurred_at": "{NOW}"}}\n\n'
        for i in range(1, 5)
    ).encode()
    with respx.mock, BugCloneSyncClient(BASE, "t") as client:
        respx.get(f"{API}/runs/r1/events").mock(
            return_value=httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        )
        iterator = client.events("r1")
        assert next(iterator).seq == 1
        iterator.close()  # type: ignore[attr-defined]


@pytest.mark.req("FR-40")
def test_sync_client_works_inside_a_running_event_loop(payloads: Any) -> None:
    async def main() -> str:
        with respx.mock, BugCloneSyncClient(BASE, "t", retry=RetryPolicy(max_retries=0)) as client:
            respx.get(f"{API}/cases/c1").mock(return_value=httpx.Response(200, json=payloads.case))
            return client.get_case("c1").id

    assert anyio.run(main) == "c1"


@pytest.mark.req("NFR-25")
def test_sync_client_validates_configuration_eagerly() -> None:
    with pytest.raises(ValidationFailedError):
        BugCloneSyncClient("http://bugclone.example.com", "t")
    client = BugCloneSyncClient(BASE, "secret-token-value")
    assert "secret-token-value" not in repr(client)
    client.close()
    client.close()
    with pytest.raises(RuntimeError):
        client.get_case("c1")
