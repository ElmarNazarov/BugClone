"""Runtime for the synchronous client: one private event loop thread (anyio blocking portal).

Running the async client on its own loop thread means the sync client works from plain scripts,
from threads and even from code that already runs inside another event loop (no
"event loop is already running" conflicts, §10.3 "sync convenience wrapper").
"""

from __future__ import annotations

import functools
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractContextManager
from types import TracebackType
from typing import Any, Self, TypeVar

import httpx
from anyio.from_thread import BlockingPortal, start_blocking_portal

from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk._http import RetryPolicy
from bugclone_sdk.client import DEFAULT_TIMEOUT, BugCloneClient
from bugclone_sdk.config import check_transport_security, resolve_api_url
from bugclone_sdk.models import ListPage, PageLike

T = TypeVar("T")


async def _anext[T](iterator: AsyncIterator[T]) -> tuple[bool, T | None]:
    try:
        return True, await anext(iterator)
    except StopAsyncIteration:
        return False, None


async def _aclose(iterator: AsyncIterator[Any]) -> None:
    close = getattr(iterator, "aclose", None)
    if close is not None:
        await close()


class SyncClientBase:
    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        home: str | os.PathLike[str] | None = None,
        timeout: httpx.Timeout | float = DEFAULT_TIMEOUT,
        retry: RetryPolicy | None = None,
        verify: bool | str = True,
        allow_insecure_http: bool | None = None,
        user_agent: str | None = None,
    ) -> None:
        # Validate configuration (URL, TLS policy) eagerly in the caller's thread.
        if verify is False:
            raise ValidationFailedError("TLS certificate validation cannot be disabled; pass a CA bundle path")
        self._base_url = resolve_api_url(base_url)
        check_transport_security(self._base_url, allow_insecure_http=allow_insecure_http)
        self._portal_cm: AbstractContextManager[BlockingPortal] = start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        self._closed = False
        try:

            async def build() -> BugCloneClient:
                return BugCloneClient(
                    base_url,
                    token,
                    home=home,
                    timeout=timeout,
                    retry=retry,
                    verify=verify,
                    allow_insecure_http=allow_insecure_http,
                    user_agent=user_agent,
                )

            self._client = self._portal.call(build)
        except BaseException:
            self._portal_cm.__exit__(None, None, None)
            raise

    @property
    def base_url(self) -> str:
        return self._base_url

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self._base_url!r})"

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the HTTP pool and stop the private event loop thread."""
        if self._closed:
            return
        self._closed = True
        try:
            self._portal.call(self._client.aclose)
        finally:
            self._portal_cm.__exit__(None, None, None)

    def _call(self, fn: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        if self._closed:
            raise RuntimeError("client is closed")
        return self._portal.call(functools.partial(fn, *args, **kwargs))

    def _iterate(self, iterator: AsyncIterator[T]) -> Iterator[T]:
        if self._closed:
            raise RuntimeError("client is closed")
        try:
            while True:
                more, item = self._portal.call(_anext, iterator)
                if not more:
                    return
                yield item  # type: ignore[misc]
        finally:
            if not self._closed:
                self._portal.call(_aclose, iterator)

    def paginate(self, fetch: Callable[..., PageLike[T]], *args: Any, **kwargs: Any) -> Iterator[T]:
        """Iterate every item of a paginated sync list method, e.g. ``paginate(client.list_cases, pid)``.

        Works with every method that accepts ``cursor=`` and returns ``Page[T]`` or ``ListPage[T]``.
        """
        cursor: str | None = kwargs.pop("cursor", None)
        seen: set[str] = set()
        while True:
            page = fetch(*args, cursor=cursor, **kwargs)
            yield from page.items
            if not page.next_cursor or page.next_cursor in seen:
                return
            seen.add(page.next_cursor)
            cursor = page.next_cursor

    def collect(
        self, fetch: Callable[..., PageLike[T]], *args: Any, max_pages: int | None = None, **kwargs: Any
    ) -> ListPage[T]:
        """Read a paginated sync list method into one ``ListPage`` (see ``BugCloneClient.collect``)."""
        if max_pages is not None and max_pages < 1:
            raise ValidationFailedError("max_pages must be at least 1")
        cursor: str | None = kwargs.pop("cursor", None)
        items: list[T] = []
        seen: set[str] = set()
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
