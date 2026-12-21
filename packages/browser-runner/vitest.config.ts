// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from "vitest/config";

// Unit tests: no browsers, no network. Real-browser tests live in test/browsers and run only via
// `pnpm test:browsers` (inside the Playwright image, see infrastructure/runner-images/browser-runner).
export default defineConfig({
  test: {
    include: ["test/**/*.test.ts"],
    exclude: ["test/browsers/**", "node_modules/**", "dist/**"],
    environment: "node",
    testTimeout: 20_000,
  },
});
