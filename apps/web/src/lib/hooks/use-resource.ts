// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export interface Resource<T> {
  data: T | undefined;
  error: unknown;
  loading: boolean;
  reload: () => void;
  setData: (value: T | undefined) => void;
}

interface ResourceState<T> {
  /** Key the data belongs to (kept across reloads of the same key). */
  key: string | null;
  /** `key#nonce` of the request that produced this state. */
  token: string | null;
  data: T | undefined;
  error: unknown;
}

/**
 * Loads data for a key; `key === null` disables loading. In-flight requests are aborted when the
 * key changes or the component unmounts, so stale responses never overwrite fresh state. State is
 * only written from request callbacks; "loading" is derived from which request the state answers.
 */
export function useResource<T>(key: string | null, loader: (signal: AbortSignal) => Promise<T>): Resource<T> {
  const [nonce, setNonce] = useState(0);
  const [state, setState] = useState<ResourceState<T>>({ key: null, token: null, data: undefined, error: null });
  const loaderRef = useRef(loader);
  const token = key === null ? null : `${key}#${nonce}`;

  useEffect(() => {
    loaderRef.current = loader;
  });

  useEffect(() => {
    if (key === null || token === null) return;
    const controller = new AbortController();
    loaderRef.current(controller.signal).then(
      (value) => {
        if (!controller.signal.aborted) setState({ key, token, data: value, error: null });
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setState((prev) => ({ key, token, data: prev.key === key ? prev.data : undefined, error: err }));
      },
    );
    return () => controller.abort();
  }, [key, token]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  const setData = useCallback(
    (value: T | undefined) => setState((prev) => ({ ...prev, key, data: value, error: prev.token === token ? null : prev.error })),
    [key, token],
  );
  return {
    data: key !== null && state.key === key ? state.data : undefined,
    error: token !== null && state.token === token ? state.error : null,
    loading: token !== null && state.token !== token,
    reload,
    setData,
  };
}

export interface PagedResource<T> {
  items: T[];
  error: unknown;
  loading: boolean;
  hasMore: boolean;
  loadMore: () => void;
  reload: () => void;
  setItems: (update: (items: T[]) => T[]) => void;
}

interface PagedState<T> {
  key: string | null;
  token: string | null;
  items: T[];
  cursor: string | null;
  error: unknown;
}

type PageLoader<T> = (cursor: string | null, signal: AbortSignal) => Promise<{ items: T[]; next_cursor?: string | null }>;

/** Cursor pagination (`limit` + opaque `next_cursor`) with "load more" semantics. */
export function usePaged<T>(key: string | null, loader: PageLoader<T>): PagedResource<T> {
  const [nonce, setNonce] = useState(0);
  const [state, setState] = useState<PagedState<T>>({ key: null, token: null, items: [], cursor: null, error: null });
  const [loadingMore, setLoadingMore] = useState(false);
  const loaderRef = useRef(loader);
  const controllerRef = useRef<AbortController | null>(null);
  const token = key === null ? null : `${key}#${nonce}`;

  useEffect(() => {
    loaderRef.current = loader;
  });

  useEffect(() => {
    if (key === null || token === null) return;
    const controller = new AbortController();
    controllerRef.current = controller;
    loaderRef.current(null, controller.signal).then(
      (page) => {
        if (!controller.signal.aborted) setState({ key, token, items: page.items, cursor: page.next_cursor ?? null, error: null });
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setState({ key, token, items: [], cursor: null, error: err });
      },
    );
    return () => controller.abort();
  }, [key, token]);

  const current = token !== null && state.token === token;
  const cursor = current ? state.cursor : null;

  const loadMore = useCallback(() => {
    const controller = controllerRef.current;
    if (!cursor || !controller || loadingMore) return;
    setLoadingMore(true);
    loaderRef.current(cursor, controller.signal).then(
      (page) => {
        if (controller.signal.aborted) return;
        setState((prev) => (prev.token === token ? { ...prev, items: [...prev.items, ...page.items], cursor: page.next_cursor ?? null } : prev));
        setLoadingMore(false);
      },
      (err: unknown) => {
        if (controller.signal.aborted) return;
        setState((prev) => (prev.token === token ? { ...prev, error: err } : prev));
        setLoadingMore(false);
      },
    );
  }, [cursor, loadingMore, token]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  const setItems = useCallback((fn: (items: T[]) => T[]) => setState((prev) => ({ ...prev, items: fn(prev.items) })), []);
  return {
    items: key !== null && state.key === key ? state.items : [],
    error: current ? state.error : null,
    loading: (token !== null && !current) || loadingMore,
    hasMore: cursor !== null,
    loadMore,
    reload,
    setItems,
  };
}
