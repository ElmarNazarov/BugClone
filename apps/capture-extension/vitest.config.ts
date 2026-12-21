// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from "vitest/config";

export default defineConfig({
  define: {
    __TARGET__: JSON.stringify("chromium"),
    __VERSION__: JSON.stringify("0.9.0"),
  },
  test: {
    include: ["test/**/*.test.ts"],
    environment: "happy-dom",
    testTimeout: 20_000,
  },
});
