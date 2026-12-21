// SPDX-License-Identifier: Apache-2.0
/**
 * Playwright end-to-end suite of the web UI (T-26, NFR-27). Run it with
 * `pnpm --filter @bugclone/web test:e2e`: scripts/e2e.mjs builds the app, starts the standalone
 * server on an ephemeral port and a pinned Playwright browser server in Docker, then sets
 * E2E_BASE_URL, PW_WS_ENDPOINT and E2E_UPSTREAM_PORT for this config. The API is mocked inside
 * the browser (e2e/mock-api.ts); downloads reach a synthetic upstream (e2e/upstream.ts).
 */
import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.E2E_BASE_URL;
const wsEndpoint = process.env.PW_WS_ENDPOINT;

if (!baseURL) {
  throw new Error("E2E_BASE_URL is not set. Run `pnpm --filter @bugclone/web test:e2e` (scripts/e2e.mjs), which starts the app and the browser server.");
}

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  outputDir: "e2e-results/artifacts",
  reporter: [["list"], ["json", { outputFile: "e2e-results/results.json" }]],
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        baseURL,
        connectOptions: wsEndpoint ? { wsEndpoint, timeout: 30_000 } : undefined,
        locale: "en-US",
        timezoneId: "UTC",
        colorScheme: "light",
        viewport: { width: 1280, height: 900 },
        acceptDownloads: true,
        trace: "retain-on-failure",
        screenshot: "only-on-failure",
      },
    },
  ],
});
