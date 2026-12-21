// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

import { useInterval } from "@/lib/hooks/use-interval";

/** Current time (ms) that re-renders every `tickMs`, for countdowns such as approval expiry. */
export function useNow(tickMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useInterval(() => setNow(Date.now()), tickMs);
  return now;
}
