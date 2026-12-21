// SPDX-License-Identifier: Apache-2.0
import { vi } from "vitest";

/** Mutable stand-in for the App Router used by the `next/navigation` mock in setup.ts. */
export const navigation = {
  pathname: "/",
  search: "",
  router: {
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
    back: vi.fn(),
    forward: vi.fn(),
    prefetch: vi.fn(),
  },
  reset() {
    this.pathname = "/";
    this.search = "";
    for (const fn of Object.values(this.router)) fn.mockReset();
  },
};
