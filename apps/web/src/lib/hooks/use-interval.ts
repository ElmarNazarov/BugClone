// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef } from "react";

/**
 * Calls `callback` every `delayMs` while `delayMs` is a positive number; `null` pauses. Polling
 * also pauses while the document is hidden, so background tabs do not keep the API busy.
 */
export function useInterval(callback: () => void, delayMs: number | null): void {
  const saved = useRef(callback);
  useEffect(() => {
    saved.current = callback;
  });
  useEffect(() => {
    if (delayMs === null || delayMs <= 0) return;
    const id = window.setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      saved.current();
    }, delayMs);
    return () => window.clearInterval(id);
  }, [delayMs]);
}
