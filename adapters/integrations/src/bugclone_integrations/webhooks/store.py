# SPDX-License-Identifier: Apache-2.0
"""Delivery-id replay protection. The API plugs in a store backed by the ``webhook_receipts`` table
(unique (provider, delivery_id)); :class:`InMemoryDeliveryStore` serves the local profile and tests."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Protocol, runtime_checkable


@runtime_checkable
class DeliveryStore(Protocol):
    async def claim(self, provider: str, delivery_id: str, *, ttl_s: int) -> bool:
        """Atomically record a delivery id; ``False`` if it was already seen (replay/duplicate)."""
        ...


class InMemoryDeliveryStore:
    def __init__(self, *, max_entries: int = 100_000, clock: Callable[[], float] = time.monotonic) -> None:
        self._entries: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._max_entries = max_entries
        self._clock = clock
        self._lock = asyncio.Lock()

    async def claim(self, provider: str, delivery_id: str, *, ttl_s: int) -> bool:
        key = (provider, delivery_id)
        async with self._lock:
            now = self._clock()
            expires = self._entries.get(key)
            if expires is not None and expires > now:
                return False
            self._entries[key] = now + ttl_s
            self._entries.move_to_end(key)
            self._purge(now)
            return True

    def _purge(self, now: float) -> None:
        """Drop expired entries from the oldest end and enforce the capacity bound (O(evicted))."""
        while self._entries:
            _key, expires = next(iter(self._entries.items()))
            if expires > now and len(self._entries) <= self._max_entries:
                break
            self._entries.popitem(last=False)

    def __len__(self) -> int:
        return len(self._entries)


__all__ = ["DeliveryStore", "InMemoryDeliveryStore"]
