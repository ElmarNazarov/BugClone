# SPDX-License-Identifier: Apache-2.0
"""SSE decoding and run-event streaming with Last-Event-ID resume (NFR-04, NFR-12)."""

from __future__ import annotations

import json
from typing import Any

import anyio
import anyio.lowlevel
import httpx
import pytest
import respx

from bugclone_sdk import BugCloneClient, InvalidResponse, ServerUnavailable
from bugclone_sdk.sse import SSEDecoder, iter_sse

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"
NOW = "2026-12-20T00:00:00Z"


def ev(seq: int, event_type: str = "stage_started", **payload: Any) -> dict[str, Any]:
    return {"run_id": "r1", "seq": seq, "event_type": event_type, "occurred_at": NOW, "payload": payload}


def sse(*events: dict[str, Any], retry: int | None = None) -> bytes:
    out = [": keep-alive\n\n"]
    if retry is not None:
        out.append(f"retry: {retry}\n\n")
    for e in events:
        out.append(f"id: {e['seq']}\nevent: {e['event_type']}\ndata: {json.dumps(e)}\n\n")
    return "".join(out).encode()


def stream_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": "text/event-stream; charset=utf-8"})


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        await anyio.lowlevel.checkpoint()

    monkeypatch.setattr("bugclone_sdk.client._sleep", fake_sleep)
    return slept


@pytest.mark.req("NFR-04")
def test_sse_decoder_follows_the_whatwg_rules() -> None:
    lines = [
        ": comment",
        "event: progress",
        "data: line one",
        "data:line two",
        "id: 41",
        "retry: 1500",
        "unknown: ignored",
        "",
        "data",
        "",
        "id: bad\x00id",
        "data: x",
        "",
    ]
    events = list(iter_sse(lines))
    assert events[0].event == "progress"
    assert events[0].data == "line one\nline two"
    assert events[0].id == "41"
    assert events[0].retry == 1500
    assert events[1].data == ""
    assert events[1].event == "message"
    assert events[2].id == "41"  # ids containing NUL are ignored; last id persists


@pytest.mark.req("NFR-04", "NFR-25")
def test_sse_decoder_bounds_event_size() -> None:
    decoder = SSEDecoder(max_event_bytes=64)
    with pytest.raises(ValueError, match="size limit"):
        for _ in range(10):
            decoder.feed("data: " + "x" * 20)


@pytest.mark.req("NFR-04", "FR-39")
async def test_stream_events_stops_at_run_terminal(client: BugCloneClient) -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1/events").mock(
            return_value=stream_response(sse(ev(1), ev(2, "oracle_completed"), ev(3, "run_terminal"), ev(4)))
        )
        seqs = [e.seq async for e in client.events("r1")]
    assert seqs == [1, 2, 3]


@pytest.mark.req("NFR-04", "NFR-12", "FR-39")
async def test_stream_resumes_with_last_event_id_and_drops_duplicates(
    client: BugCloneClient, payloads: Any, no_sleep: list[float]
) -> None:
    with respx.mock:
        route = respx.get(f"{API}/runs/r1/events").mock(
            side_effect=[
                stream_response(sse(ev(1), ev(2), retry=250)),
                httpx.ConnectError("dropped"),
                stream_response(sse(ev(2), ev(3), ev(4, "run_terminal"))),
            ]
        )
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json={**payloads.run, "status": "SEARCHING"}))
        seqs = [e.seq async for e in client.stream_events("r1", after=0)]
    assert seqs == [1, 2, 3, 4]
    headers = [call.request.headers.get("Last-Event-ID") for call in route.calls]
    assert headers == ["0", "2", "2"]
    assert 0.25 in no_sleep  # server-provided retry interval honoured


@pytest.mark.req("NFR-12", "FR-39")
async def test_expired_cursor_falls_back_to_json_catch_up(client: BugCloneClient, payloads: Any) -> None:
    gone = {"error": {"code": "GONE", "message": "cursor expired", "details": {}}}
    with respx.mock:
        respx.get(f"{API}/runs/r1/events", headers={"Accept": "text/event-stream"}).mock(
            return_value=httpx.Response(410, json=gone)
        )
        catch_up = respx.get(f"{API}/runs/r1/events", params={"after": "5"}).mock(
            return_value=httpx.Response(200, json=[ev(6), ev(7, "run_terminal")])
        )
        seqs = [e.seq async for e in client.stream_events("r1", after=5)]
    assert seqs == [6, 7]
    assert catch_up.called


@pytest.mark.req("NFR-04")
async def test_json_events_response_is_polled_until_terminal(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1/events").mock(
            side_effect=[
                httpx.Response(200, json=[ev(1)]),
                httpx.Response(200, json={"items": [ev(1), ev(2, "run_terminal")]}),
            ]
        )
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json={**payloads.run, "status": "SEARCHING"}))
        seqs = [e.seq async for e in client.stream_events("r1")]
    assert seqs == [1, 2]


@pytest.mark.req("NFR-04", "FR-39")
async def test_stream_closed_after_terminal_run_catches_up_and_stops(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1/events", headers={"Accept": "text/event-stream"}).mock(
            return_value=stream_response(sse(ev(1)))
        )
        respx.get(f"{API}/runs/r1/events", params={"after": "1"}).mock(
            return_value=httpx.Response(200, json=[ev(2, "run_terminal")])
        )
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json={**payloads.run, "status": "COMPLETED"}))
        seqs = [e.seq async for e in client.stream_events("r1")]
    assert seqs == [1, 2]


@pytest.mark.req("NFR-04", "FR-39")
async def test_terminal_catch_up_reads_every_event_page(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.get(f"{API}/runs/r1/events", headers={"Accept": "text/event-stream"}).mock(
            return_value=stream_response(sse(ev(1)))
        )
        first = respx.get(f"{API}/runs/r1/events", params={"after": "1", "limit": "1000"}).mock(
            return_value=httpx.Response(200, json={"items": [ev(2), ev(3)], "next_cursor": "3"})
        )
        second = respx.get(f"{API}/runs/r1/events", params={"after": "3", "limit": "1000"}).mock(
            return_value=httpx.Response(200, json={"items": [ev(4, "run_terminal")], "next_cursor": None})
        )
        respx.get(f"{API}/runs/r1").mock(return_value=httpx.Response(200, json={**payloads.run, "status": "COMPLETED"}))
        seqs = [e.seq async for e in client.stream_events("r1")]
    assert seqs == [1, 2, 3, 4]
    assert first.called and second.called


@pytest.mark.req("NFR-04")
async def test_follow_false_returns_after_one_connection(client: BugCloneClient) -> None:
    with respx.mock:
        route = respx.get(f"{API}/runs/r1/events").mock(return_value=stream_response(sse(ev(1), ev(2))))
        seqs = [e.seq async for e in client.stream_events("r1", follow=False)]
    assert seqs == [1, 2]
    assert route.call_count == 1


@pytest.mark.req("NFR-04", "T-27")
async def test_reconnects_are_bounded(client: BugCloneClient) -> None:
    with respx.mock:
        route = respx.get(f"{API}/runs/r1/events").mock(side_effect=httpx.ConnectError("down"))
        with pytest.raises(ServerUnavailable):
            [e async for e in client.stream_events("r1", max_reconnects=2)]
    assert route.call_count == 3


@pytest.mark.req("NFR-04", "T-27")
async def test_malformed_event_payload_is_reported(client: BugCloneClient) -> None:
    body = b'id: 1\ndata: {"seq": "not-a-number"}\n\n'
    with respx.mock:
        respx.get(f"{API}/runs/r1/events").mock(return_value=stream_response(body))
        with pytest.raises(InvalidResponse):
            [e async for e in client.stream_events("r1")]


@pytest.mark.req("T-01")
async def test_stream_authorization_errors_are_not_retried(client: BugCloneClient) -> None:
    from bugclone_sdk import NotFound

    with respx.mock:
        route = respx.get(f"{API}/runs/r9/events").mock(
            return_value=httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "no such run"}})
        )
        with pytest.raises(NotFound):
            [e async for e in client.stream_events("r9")]
    assert route.call_count == 1
