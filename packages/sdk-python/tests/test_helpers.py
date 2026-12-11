"""Pagination iterators, uploads, downloads and polling helpers."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import anyio
import anyio.lowlevel
import httpx
import pytest
import respx

from bugclone_domain.enums import RunStatus
from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk import (
    ApprovalInvalid,
    ApprovalRequired,
    BugCloneClient,
    Conflict,
    ConnectionFailed,
    ListPage,
    PolicyDenied,
    RetryPolicy,
    WaitTimeout,
)

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_sleep(seconds: float) -> None:
        await anyio.lowlevel.checkpoint()

    monkeypatch.setattr("bugclone_sdk.client._sleep", fake_sleep)
    monkeypatch.setattr("bugclone_sdk._http._sleep", fake_sleep)


@pytest.mark.req("FR-40")
async def test_paginate_follows_cursors(client: BugCloneClient, payloads: Any) -> None:
    c2, c3 = {**payloads.case, "id": "c2"}, {**payloads.case, "id": "c3"}
    with respx.mock:
        route = respx.get(f"{API}/projects/p1/cases").mock(
            side_effect=[
                httpx.Response(200, json=payloads.page(payloads.case, c2, next_cursor="n1")),
                httpx.Response(200, json=payloads.page(c3)),
            ]
        )
        ids = [case.id async for case in client.paginate(client.list_cases, "p1", limit=2)]
    assert ids == ["c1", "c2", "c3"]
    assert [call.request.url.params.get("cursor") for call in route.calls] == [None, "n1"]
    assert all(call.request.url.params["limit"] == "2" for call in route.calls)


@pytest.mark.req("FR-40")
async def test_paginate_stops_on_repeated_cursor(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.get(f"{API}/projects").mock(
            return_value=httpx.Response(200, json=payloads.page(payloads.project, next_cursor="same"))
        )
        items = [p async for p in client.paginate(client.list_projects)]
    assert len(items) == 2
    assert route.call_count == 2


@pytest.mark.req("FR-40")
async def test_limit_is_validated(client: BugCloneClient) -> None:
    with pytest.raises(ValidationFailedError):
        await client.list_projects(limit=0)
    with pytest.raises(ValidationFailedError):
        await client.list_projects(limit=101)


@pytest.mark.req("FR-04", "NFR-08")
async def test_upload_from_path_is_multipart_and_retried_from_start(
    client: BugCloneClient, payloads: Any, tmp_path: Path
) -> None:
    src = tmp_path / "evidence.png"
    src.write_bytes(b"\x89PNG-data")
    with respx.mock:
        route = respx.post(f"{API}/projects/p1/artifacts").mock(
            side_effect=[httpx.ConnectError("refused"), httpx.Response(201, json=payloads.artifact)]
        )
        artifact = await client.upload_artifact("p1", src, role="screenshot")
    assert artifact.id == "a1"
    assert route.call_count == 2
    for call in route.calls:
        content = call.request.read()
        assert b'name="file"; filename="evidence.png"' in content
        assert b"\x89PNG-data" in content
        assert b'name="role"' in content and b"screenshot" in content
        assert call.request.headers["content-type"].startswith("multipart/form-data")
    assert len({call.request.headers["Idempotency-Key"] for call in route.calls}) == 1


@pytest.mark.req("FR-04")
async def test_upload_from_non_seekable_stream_is_not_retried(client: BugCloneClient) -> None:
    class Pipe(io.RawIOBase):
        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def readinto(self, b: Any) -> int:
            return 0

    with respx.mock:
        route = respx.post(f"{API}/projects/p1/artifacts").mock(side_effect=httpx.ReadTimeout("lost"))
        with pytest.raises(ConnectionFailed):
            await client.upload_artifact("p1", Pipe(), role="log", filename="app.log")
    assert route.call_count == 1


@pytest.mark.req("FR-04")
async def test_upload_rejects_missing_file(client: BugCloneClient, tmp_path: Path) -> None:
    with pytest.raises(ValidationFailedError):
        await client.upload_artifact("p1", tmp_path / "missing.png", role="screenshot")


@pytest.mark.req("NFR-25", "T-25")
async def test_download_uses_signed_link_on_same_origin(client: BugCloneClient, payloads: Any, tmp_path: Path) -> None:
    with respx.mock:
        respx.post(f"{API}/artifacts/a1/download-link").mock(return_value=httpx.Response(200, json=payloads.link))
        dl = respx.get(f"{API}/artifacts/a1/download").mock(return_value=httpx.Response(200, content=b"payload"))
        target = await client.download_artifact_to("a1", tmp_path / "out" / "a1.bin")
    assert target.read_bytes() == b"payload"
    assert dl.calls.last.request.url.params["token"] == "dl-token"
    assert not (tmp_path / "out" / "a1.bin.part").exists()


@pytest.mark.req("NFR-25", "T-25")
async def test_download_refuses_cross_origin_link(client: BugCloneClient, payloads: Any, tmp_path: Path) -> None:
    link = {**payloads.link, "url": "https://evil.example.com/steal"}
    with respx.mock:
        respx.post(f"{API}/artifacts/a1/download-link").mock(return_value=httpx.Response(200, json=link))
        with pytest.raises(ValidationFailedError):
            await client.download_artifact("a1")


@pytest.mark.req("NFR-10", "NFR-25")
async def test_download_size_limit_and_no_partial_file(client: BugCloneClient, tmp_path: Path) -> None:
    with respx.mock:
        respx.get(f"{API}/artifacts/a1/download").mock(return_value=httpx.Response(200, content=b"x" * 100))
        with pytest.raises(ValidationFailedError):
            await client.download_artifact_to("a1", tmp_path / "big.bin", token="t", max_bytes=10)
    assert not (tmp_path / "big.bin").exists()
    assert not (tmp_path / "big.bin.part").exists()


@pytest.mark.req("NFR-10", "NFR-25")
async def test_download_prefix_stops_at_the_cap(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.post(f"{API}/artifacts/a1/download-link").mock(return_value=httpx.Response(200, json=payloads.link))
        respx.get(f"{API}/artifacts/a1/download").mock(return_value=httpx.Response(200, content=b"abcdefghij"))
        assert await client.download_artifact_prefix("a1", 4) == (b"abcd", True)
        assert await client.download_artifact_prefix("a1", 10) == (b"abcdefghij", False)
        assert await client.download_artifact_prefix("a1", 0, token="t") == (b"", True)
    with pytest.raises(ValidationFailedError):
        await client.download_artifact_prefix("a1", -1, token="t")


@pytest.mark.req("NFR-25")
async def test_download_does_not_overwrite_without_consent(client: BugCloneClient, tmp_path: Path) -> None:
    existing = tmp_path / "keep.bin"
    existing.write_bytes(b"keep")
    with pytest.raises(ValidationFailedError):
        await client.download_artifact_to("a1", existing, token="t")
    assert existing.read_bytes() == b"keep"


@pytest.mark.req("FR-36", "T-21")
async def test_download_capsule_reports_pending_approval(client: BugCloneClient, payloads: Any, tmp_path: Path) -> None:
    pending = {**payloads.capsule, "artifact_id": None, "pending_approval_id": "ap-9", "export_gate": "NEEDS_REVIEW"}
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json=pending))
        respx.get(f"{API}/approvals/ap-9").mock(
            return_value=httpx.Response(200, json={**payloads.approval, "id": "ap-9"})
        )
        with pytest.raises(ApprovalRequired) as info:
            await client.download_capsule("cap1", tmp_path / "c.bcz")
    assert info.value.approval_id == "ap-9"
    assert not (tmp_path / "c.bcz").exists()


@pytest.mark.req("FR-36", "T-21")
async def test_download_capsule_streams_the_bcz_once_the_export_is_approved(
    client: BugCloneClient, payloads: Any, tmp_path: Path
) -> None:
    """The API keeps ``pending_approval_id`` after the decision: an APPROVED approval must not block the download."""
    approved = {**payloads.capsule, "pending_approval_id": "ap1"}
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json=approved))
        respx.get(f"{API}/approvals/ap1").mock(
            return_value=httpx.Response(200, json={**payloads.approval, "status": "APPROVED"})
        )
        respx.post(f"{API}/artifacts/a9/download-link").mock(
            return_value=httpx.Response(200, json={**payloads.link, "url": "/api/v1/artifacts/a9/download?token=z"})
        )
        respx.get(f"{API}/artifacts/a9/download").mock(return_value=httpx.Response(200, content=b"PK\x03\x04"))
        path = await client.download_capsule("cap1", tmp_path / "c.bcz")
    assert path.read_bytes() == b"PK\x03\x04"


@pytest.mark.req("FR-36", "T-21", "T-29")
@pytest.mark.parametrize(
    ("status", "error", "code"),
    [
        ("REJECTED", PolicyDenied, "POLICY_DENIED"),
        ("EXPIRED", ApprovalInvalid, "APPROVAL_EXPIRED"),
        ("SUPERSEDED", ApprovalInvalid, "APPROVAL_SCOPE_MISMATCH"),
        ("CONSUMED", Conflict, "CONFLICT"),
    ],
)
async def test_download_capsule_follows_the_export_approval_status(
    client: BugCloneClient, payloads: Any, tmp_path: Path, status: str, error: type[Exception], code: str
) -> None:
    capsule = {**payloads.capsule, "pending_approval_id": "ap1"}
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json=capsule))
        mock.get(f"{API}/approvals/ap1").mock(
            return_value=httpx.Response(200, json={**payloads.approval, "status": status})
        )
        link = mock.post(f"{API}/artifacts/a9/download-link")
        with pytest.raises(error) as info:
            await client.download_capsule("cap1", tmp_path / "c.bcz")
    assert not link.called
    assert info.value.raw_code == code  # type: ignore[attr-defined]
    assert info.value.details["approval_status"] == status  # type: ignore[attr-defined]


@pytest.mark.req("FR-36", "T-21")
@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"revoked": True, "pending_approval_id": "ap1"}, PolicyDenied),
        ({"export_gate": "BLOCKED", "pending_approval_id": "ap1"}, PolicyDenied),
        ({"pending_approval_id": None}, Conflict),
    ],
    ids=["revoked", "gate-blocked", "export-not-requested"],
)
async def test_download_capsule_refuses_without_contacting_the_approval(
    client: BugCloneClient, payloads: Any, tmp_path: Path, changes: dict[str, Any], error: type[Exception]
) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json={**payloads.capsule, **changes}))
        approval = mock.get(f"{API}/approvals/ap1")
        with pytest.raises(error):
            await client.download_capsule("cap1", tmp_path / "c.bcz")
    assert not approval.called


@pytest.mark.req("FR-36", "T-21")
async def test_download_capsule_needs_a_built_artifact(client: BugCloneClient, payloads: Any, tmp_path: Path) -> None:
    capsule = {**payloads.capsule, "artifact_id": None, "pending_approval_id": "ap1"}
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json=capsule))
        respx.get(f"{API}/approvals/ap1").mock(
            return_value=httpx.Response(200, json={**payloads.approval, "status": "APPROVED"})
        )
        with pytest.raises(Conflict, match="not built"):
            await client.download_capsule("cap1", tmp_path / "c.bcz")


@pytest.mark.req("FR-39")
async def test_wait_for_run_polls_until_terminal(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        route = respx.get(f"{API}/runs/r1").mock(
            side_effect=[
                httpx.Response(200, json={**payloads.run, "status": "PROVISIONING"}),
                httpx.Response(200, json={**payloads.run, "status": "VERIFYING"}),
                httpx.Response(200, json={**payloads.run, "status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION"}),
            ]
        )
        run = await client.wait_for_run("r1")
    assert run.status is RunStatus.COMPLETED
    assert route.call_count == 3


@pytest.mark.req("FR-39")
async def test_wait_for_run_can_stop_on_approval(client: BugCloneClient, payloads: Any) -> None:
    waiting = {**payloads.run, "status": "WAITING_APPROVAL", "pending_approval_id": "ap1"}
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json=waiting))
        run = await client.wait_for_run("r1", stop_on=lambda r: r.status is RunStatus.WAITING_APPROVAL)
    assert run.pending_approval_id == "ap1"


@pytest.mark.req("FR-39", "T-22")
async def test_wait_for_run_times_out(payloads: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bugclone_sdk.client._sleep", anyio.sleep)
    with respx.mock:
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json={**payloads.run, "status": "SEARCHING"}))
        async with BugCloneClient(BASE, "t", retry=RetryPolicy(max_retries=0)) as c:
            with pytest.raises(WaitTimeout) as info:
                await c.wait_for_run("r1", timeout=0.2, poll_interval=0.05)
    assert isinstance(info.value, TimeoutError)
    assert (info.value.resource, info.value.resource_id, info.value.last_status) == ("run", "r1", "SEARCHING")
    assert info.value.last is not None and info.value.timeout == pytest.approx(0.2)
    assert "r1" in str(info.value) and "SEARCHING" in str(info.value)


@pytest.mark.req("FR-36", "T-22")
async def test_wait_for_capsule_raises_the_typed_timeout(payloads: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bugclone_sdk.client._sleep", anyio.sleep)
    building = {**payloads.capsule, "artifact_id": None, "verification_state": "PENDING"}
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(return_value=httpx.Response(200, json=building))
        async with BugCloneClient(BASE, "t", retry=RetryPolicy(max_retries=0)) as c:
            with pytest.raises(WaitTimeout) as info:
                await c.wait_for_capsule("cap1", timeout=0.15, poll_interval=0.05)
    assert info.value.resource == "capsule" and info.value.last.id == "cap1"


@pytest.mark.req("FR-39")
async def test_wait_rejects_a_negative_timeout(client: BugCloneClient) -> None:
    with pytest.raises(ValidationFailedError):
        await client.wait_for_run("r1", timeout=-1)


@pytest.mark.req("FR-40")
async def test_list_pages_stay_lists_and_paginate(client: BugCloneClient, payloads: Any) -> None:
    second = {**payloads.case_artifact, "role": "log"}
    with respx.mock:
        route = respx.get(f"{API}/cases/c1/artifacts").mock(
            side_effect=[
                httpx.Response(200, json=payloads.page(payloads.case_artifact, next_cursor="n1")),
                httpx.Response(200, json=payloads.page(second)),
            ]
        )
        items = [a async for a in client.paginate(client.list_case_artifacts, "c1", limit=1)]
    assert [a.role.value for a in items] == ["screenshot", "log"]
    assert route.calls[1].request.url.params["cursor"] == "n1"
    page = ListPage([1, 2], "next")
    assert page == [1, 2] and page.items == [1, 2] and page.next_cursor == "next" and "next" in repr(page)


@pytest.mark.req("FR-40", "FR-39")
async def test_case_approvals_filter_on_the_server_and_tolerate_an_older_api(
    client: BugCloneClient, payloads: Any
) -> None:
    approved = {**payloads.approval, "id": "ap2", "status": "APPROVED"}
    plan = {**payloads.approval, "id": "ap3", "approval_type": "LAUNCH_PLAN"}
    with respx.mock:
        route = respx.get(f"{API}/cases/c1/approvals").mock(
            return_value=httpx.Response(200, json=payloads.page(payloads.approval, approved, plan, next_cursor="k"))
        )
        pending = await client.list_case_approvals("c1", status="pending", approval_type="EXPORT_CAPSULE")
    assert [a.id for a in pending] == ["ap1"] and pending.next_cursor == "k"
    params = route.calls.last.request.url.params
    assert (params["status"], params["approval_type"]) == ("PENDING", "EXPORT_CAPSULE")


@pytest.mark.req("FR-40")
async def test_collect_reads_every_page_or_stops_with_a_cursor(client: BugCloneClient, payloads: Any) -> None:
    c2, c3 = {**payloads.case, "id": "c2"}, {**payloads.case, "id": "c3"}
    responses = [
        httpx.Response(200, json=payloads.page(payloads.case, next_cursor="n1")),
        httpx.Response(200, json=payloads.page(c2, next_cursor="n2")),
        httpx.Response(200, json=payloads.page(c3)),
    ]
    with respx.mock:
        route = respx.get(f"{API}/projects/p1/cases").mock(side_effect=responses)
        everything = await client.collect(client.list_cases, "p1", limit=1)
    assert [c.id for c in everything] == ["c1", "c2", "c3"] and everything.next_cursor is None
    assert [call.request.url.params.get("cursor") for call in route.calls] == [None, "n1", "n2"]
    with respx.mock:
        respx.get(f"{API}/projects/p1/cases").mock(side_effect=responses[:1])
        first = await client.collect(client.list_cases, "p1", max_pages=1)
    assert [c.id for c in first] == ["c1"] and first.next_cursor == "n1"
    with pytest.raises(ValidationFailedError):
        await client.collect(client.list_cases, "p1", max_pages=0)


@pytest.mark.req("FR-39")
async def test_run_event_cursor_must_be_a_sequence(client: BugCloneClient, payloads: Any) -> None:
    with pytest.raises(ValidationFailedError):
        await client.list_run_events("r1", cursor="not-a-seq")
    with pytest.raises(ValidationFailedError):
        await client.list_run_events("r1", limit=1001)
    with respx.mock:
        route = respx.get(f"{API}/runs/r1/events").mock(
            return_value=httpx.Response(200, json=payloads.page(payloads.event))
        )
        await client.list_run_events("r1", after=2, cursor="9")
    assert route.calls.last.request.url.params["after"] == "9"


@pytest.mark.req("NFR-25", "T-25")
async def test_download_link_is_resolved_against_the_api_origin(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.post(f"{API}/artifacts/a1/download-link").mock(return_value=httpx.Response(200, json=payloads.link))
        link = await client.create_download_link("a1")
    assert link.url == f"{API}/artifacts/a1/download?token=dl-token"


@pytest.mark.req("FR-16")
async def test_visual_comparison_validates_masks_and_threshold(client: BugCloneClient) -> None:
    with pytest.raises(ValidationFailedError):
        await client.get_visual_comparison("c1", threshold=256)
    with pytest.raises(ValidationFailedError):
        await client.get_visual_comparison("c1", masks=[(0, 0, 1)])


@pytest.mark.req("FR-39", "DT-01")
async def test_wait_for_campaign_stops_when_paused(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.get(f"{API}/discovery/campaigns/cm1").mock(
            side_effect=[
                httpx.Response(200, json=payloads.campaign),
                httpx.Response(200, json={**payloads.campaign, "status": "PAUSED"}),
            ]
        )
        campaign = await client.wait_for_campaign("cm1")
    assert campaign.status.value == "PAUSED"


@pytest.mark.req("FR-36")
async def test_wait_for_capsule_returns_when_ready(client: BugCloneClient, payloads: Any) -> None:
    building = {**payloads.capsule, "artifact_id": None, "verification_state": "PENDING"}
    with respx.mock:
        respx.get(f"{API}/capsules/cap1").mock(
            side_effect=[httpx.Response(200, json=building), httpx.Response(200, json=payloads.capsule)]
        )
        capsule = await client.wait_for_capsule("cap1")
    assert capsule.artifact_id == "a9"


@pytest.mark.req("FR-40")
async def test_attach_defaults_role_from_artifact(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.get(f"{API}/artifacts/a1").mock(return_value=httpx.Response(200, json=payloads.artifact))
        route = respx.post(f"{API}/cases/c1/artifacts").mock(
            return_value=httpx.Response(201, json=payloads.case_artifact)
        )
        await client.attach("c1", "a1")
    assert b'"role":"screenshot"' in route.calls.last.request.content.replace(b" ", b"")


@pytest.mark.req("FR-40")
def test_sync_paging_helpers_follow_cursors_and_stop_on_repeats() -> None:
    from bugclone_sdk.paging import collect_sync, paginate_sync

    pages = {None: ListPage([1, 2], "a"), "a": ListPage([3], "b"), "b": ListPage([4], "a")}
    calls: list[str | None] = []

    def fetch(*, cursor: str | None = None, limit: int | None = None) -> ListPage[int]:
        calls.append(cursor)
        return pages[cursor]

    assert list(paginate_sync(fetch, limit=2)) == [1, 2, 3, 4]
    assert calls == [None, "a", "b"]
    first_two = collect_sync(fetch, max_pages=2)
    assert first_two == [1, 2, 3] and first_two.next_cursor == "b"
    assert collect_sync(fetch, cursor="b") == [4, 3]  # the start cursor counts as seen
    with pytest.raises(ValidationFailedError):
        collect_sync(fetch, max_pages=0)
