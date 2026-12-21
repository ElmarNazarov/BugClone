// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from "vitest/config";

// Real-browser suite: launches Chromium, Firefox and WebKit through playwright-core. Each engine is
// skipped (never faked) when its executable is not installed, e.g. on a developer host.
export default defineConfig({
  test: {
    include: ["test/browsers/**/*.test.ts"],
    environment: "node",
    testTimeout: 120_000,
    hookTimeout: 120_000,
    fileParallelism: false,
  },
});
