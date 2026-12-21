// SPDX-License-Identifier: Apache-2.0
/**
 * Cursor paging helpers (mirror `bugclone_sdk.paging`). Every list method of the client takes `cursor`
 * and returns a `Page<T>` or a `ListPage<T>` (both are `PageLike<T>`). The helpers follow `next_cursor`
 * and stop on the last page or on a repeated cursor, so a misbehaving server cannot make them loop.
 * The starting cursor counts as already seen.
 */
import { ValidationFailedError } from "./errors.js";
import type { ListPage, PageLike } from "./types.js";

/** Reads one page; `cursor` is `undefined` for the first page. */
export type PageFetcher<T> = (cursor: string | undefined) => Promise<PageLike<T>>;

export interface PaginateOptions {
  /** Start at this cursor instead of the first page. */
  cursor?: string | null | undefined;
}

export interface CollectOptions extends PaginateOptions {
  /** Read at most this many pages; the result's `next_cursor` then continues (`null` when all were read). */
  maxPages?: number | undefined;
}

/** Wrap one page as a `ListPage`: an array with non-enumerable `items` and `next_cursor`. */
export function listPage<T>(items: readonly T[], nextCursor: string | null = null): ListPage<T> {
  const page = [...items] as T[];
  Object.defineProperty(page, "next_cursor", { value: nextCursor, enumerable: false });
  Object.defineProperty(page, "items", { get: () => [...page], enumerable: false });
  return page as ListPage<T>;
}

/**
 * Iterate every item of a cursor-paginated list:
 * `for await (const c of paginate((cursor) => client.listCases(pid, { cursor }))) ...`.
 */
export async function* paginate<T>(fetchPage: PageFetcher<T>, options: PaginateOptions = {}): AsyncGenerator<T> {
  let cursor = options.cursor ?? undefined;
  const seen = new Set<string>(cursor ? [cursor] : []);
  for (;;) {
    const page = await fetchPage(cursor);
    yield* page.items;
    const next = page.next_cursor;
    if (!next || seen.has(next)) return;
    seen.add(next);
    cursor = next;
  }
}

/**
 * Read a cursor-paginated list into one `ListPage`: every page, or at most `maxPages` pages (the
 * result's `next_cursor` then continues where it stopped; it is `null` once the last page was read).
 */
export async function collect<T>(fetchPage: PageFetcher<T>, options: CollectOptions = {}): Promise<ListPage<T>> {
  const maxPages = options.maxPages;
  if (maxPages !== undefined && (!Number.isInteger(maxPages) || maxPages < 1)) {
    throw new ValidationFailedError("maxPages must be at least 1");
  }
  let cursor = options.cursor ?? undefined;
  const seen = new Set<string>(cursor ? [cursor] : []);
  const items: T[] = [];
  let pages = 0;
  for (;;) {
    const page = await fetchPage(cursor);
    for (const item of page.items) items.push(item);
    pages += 1;
    const next = page.next_cursor;
    if (!next || seen.has(next)) return listPage(items, null);
    if (maxPages !== undefined && pages >= maxPages) return listPage(items, next);
    seen.add(next);
    cursor = next;
  }
}
