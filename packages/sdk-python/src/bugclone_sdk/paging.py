# SPDX-License-Identifier: Apache-2.0
"""Cursor paging helpers shared by the async and sync clients, the CLI and the MCP server.

Every list method of the SDK takes ``cursor=`` and returns ``Page[T]`` or :class:`~bugclone_sdk.models.ListPage`
(both satisfy :class:`~bugclone_sdk.models.PageLike`). These helpers follow ``next_cursor`` and stop on the
last page or on a repeated cursor (a misbehaving server cannot make them loop forever).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any

from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk.models import ListPage, PageLike


def _check(max_pages: int | None) -> None:
    if max_pages is not None and max_pages < 1:
        raise ValidationFailedError("max_pages must be at least 1")


async def paginate[T](fetch: Callable[..., Awaitable[PageLike[T]]], *args: Any, **kwargs: Any) -> AsyncIterator[T]:
    """Iterate every item of an async list method, e.g. ``paginate(client.list_cases, project_id)``."""
    cursor: str | None = kwargs.pop("cursor", None)
    seen: set[str] = {cursor} if cursor else set()
    while True:
        page = await fetch(*args, cursor=cursor, **kwargs)
        for item in page.items:
            yield item
        if not page.next_cursor or page.next_cursor in seen:
            return
        seen.add(page.next_cursor)
        cursor = page.next_cursor


async def collect[T](
    fetch: Callable[..., Awaitable[PageLike[T]]], *args: Any, max_pages: int | None = None, **kwargs: Any
) -> ListPage[T]:
    """Read an async list method into one :class:`ListPage`.

    Starts at ``cursor=`` (default: the first page) and reads until the last page, or at most ``max_pages``
    pages; ``next_cursor`` of the result then continues (``None`` when every page was read). Other keyword
    arguments (``limit=``, filters) go to every call.
    """
    _check(max_pages)
    cursor: str | None = kwargs.pop("cursor", None)
    items: list[T] = []
    seen: set[str] = {cursor} if cursor else set()
    pages = 0
    while True:
        page = await fetch(*args, cursor=cursor, **kwargs)
        items.extend(page.items)
        pages += 1
        if not page.next_cursor or page.next_cursor in seen:
            return ListPage(items, None)
        if max_pages is not None and pages >= max_pages:
            return ListPage(items, page.next_cursor)
        seen.add(page.next_cursor)
        cursor = page.next_cursor


def paginate_sync[T](fetch: Callable[..., PageLike[T]], *args: Any, **kwargs: Any) -> Iterator[T]:
    """Blocking twin of :func:`paginate` for the sync client's list methods."""
    cursor: str | None = kwargs.pop("cursor", None)
    seen: set[str] = {cursor} if cursor else set()
    while True:
        page = fetch(*args, cursor=cursor, **kwargs)
        yield from page.items
        if not page.next_cursor or page.next_cursor in seen:
            return
        seen.add(page.next_cursor)
        cursor = page.next_cursor


def collect_sync[T](
    fetch: Callable[..., PageLike[T]], *args: Any, max_pages: int | None = None, **kwargs: Any
) -> ListPage[T]:
    """Blocking twin of :func:`collect` for the sync client's list methods."""
    _check(max_pages)
    cursor: str | None = kwargs.pop("cursor", None)
    items: list[T] = []
    seen: set[str] = {cursor} if cursor else set()
    pages = 0
    while True:
        page = fetch(*args, cursor=cursor, **kwargs)
        items.extend(page.items)
        pages += 1
        if not page.next_cursor or page.next_cursor in seen:
            return ListPage(items, None)
        if max_pages is not None and pages >= max_pages:
            return ListPage(items, page.next_cursor)
        seen.add(page.next_cursor)
        cursor = page.next_cursor


__all__ = ["collect", "collect_sync", "paginate", "paginate_sync"]
