# SPDX-License-Identifier: Apache-2.0
"""WebSocket event transport (FP-11, FT-10).

One WebSocket connection carries JSON envelopes; the logical channel, key, correlation token, message
id and payload are read from configurable fields. Capture alone is not a check: the recorded log is
judged by :func:`bugclone_dependencies.event_oracle.evaluate_events`.

Only sandbox-local ``ws://`` / ``wss://`` URLs are used; proxies from the environment are ignored.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from bugclone_dependencies.events import EventLog

RAW_CHANNEL = "_raw"


class WebSocketEventTransport:
    def __init__(
        self,
        url: str,
        *,
        channel_field: str = "channel",
        key_field: str = "key",
        correlation_field: str = "correlation_token",
        message_id_field: str = "message_id",
        payload_field: str = "payload",
        open_timeout_s: float = 10.0,
        max_message_bytes: int = 1024 * 1024,
    ) -> None:
        if urlsplit(url).scheme not in ("ws", "wss"):
            raise ValueError("websocket transport needs a ws:// or wss:// URL")
        self._url = url
        self._fields = (channel_field, key_field, correlation_field, message_id_field, payload_field)
        self._open_timeout = open_timeout_s
        self._max = max_message_bytes
        self._ws: Any | None = None
        self._task: asyncio.Task[None] | None = None
        self._log: EventLog | None = None
        self._channels: set[str] = set()
        self.connection_errors: list[str] = []

    async def open(self, log: EventLog, channels: Sequence[str]) -> None:
        from websockets.asyncio.client import connect

        self._log = log
        self._channels = set(channels)
        self._ws = await connect(
            self._url, open_timeout=self._open_timeout, max_size=self._max, proxy=None, compression=None
        )
        self._task = asyncio.create_task(self._reader())

    async def _reader(self) -> None:
        from websockets.exceptions import ConnectionClosed

        assert self._ws is not None and self._log is not None
        ch_f, key_f, corr_f, id_f, payload_f = self._fields
        try:
            async for raw in self._ws:
                text = raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace")
                try:
                    msg = json.loads(text)
                except ValueError:
                    msg = None
                if not isinstance(msg, dict):
                    if RAW_CHANNEL in self._channels:
                        await self._log.append(direction="delivered", channel=RAW_CHANNEL, payload=text)
                    continue
                channel = str(msg.get(ch_f, RAW_CHANNEL))
                if self._channels and channel not in self._channels:
                    continue
                key = msg.get(key_f)
                corr = msg.get(corr_f)
                mid = msg.get(id_f)
                await self._log.append(
                    direction="delivered",
                    channel=channel,
                    key=None if key is None else str(key),
                    correlation_token=None if corr is None else str(corr),
                    message_id=None if mid is None else str(mid),
                    payload=msg.get(payload_f, msg),
                )
        except ConnectionClosed as exc:
            if exc.rcvd is None or exc.rcvd.code not in (1000, 1001):
                self.connection_errors.append("websocket closed abnormally")

    async def publish(
        self, channel: str, *, key: str | None, correlation_token: str | None, payload: Any, message_id: str
    ) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("websocket transport is not open")
        ch_f, key_f, corr_f, id_f, payload_f = self._fields
        envelope = {ch_f: channel, key_f: key, corr_f: correlation_token, id_f: message_id, payload_f: payload}
        await self._ws.send(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")))
        return {}

    async def close(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._ws = None
        self._task = None
        if self.connection_errors:
            raise ConnectionError("; ".join(self.connection_errors))
