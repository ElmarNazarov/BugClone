// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { UiPlanSchema } from "../src/contract.js";
import { executePlan } from "../src/executor.js";
import { type BrowserLauncher } from "../src/launcher.js";
import { fakeLauncher } from "./fakes.js";

let dir: string;
beforeEach(() => {
  dir = mkdtempSync(path.join(os.tmpdir(), "bctest-launch-"));
});
afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

/** A Playwright-shaped launch failure: the executable exists, the cause is only in the browser's stderr. */
const CRASH = [
  "browserType.launch: Target page, context or browser has been closed",
  "Browser logs:",
  "",
  "<launching> /ms-playwright/chromium-1/chrome-linux/chrome --headless",
  "<launched> pid=42",
  "[pid=42][err] [0101/000000.000000:ERROR:headless_shell.cc(1)] Running in headless mode.",
  "[pid=42][err] mkdir /tmp/.chromium-home: Read-only file system",
  "[pid=42][err] FATAL: Failed to create the profile directory",
].join("\n");

function crashingLauncher(): BrowserLauncher {
  const ok = fakeLauncher();
  return {
    async launch(name, timeoutMs) {
      if (name === "chromium") throw new Error(CRASH);
      return ok.launch(name, timeoutMs);
    },
    devices: () => ok.devices(),
  };
}

describe("browser launch failures carry their cause and an actionable remediation", () => {
  // Regression for 04b59b7: a browser whose executable is present but which failed to start was
  // reported with the generic "not installed" remediation and without the stderr cause.
  test("[FR-23] [FP-07] a present-but-crashing engine reports its stderr cause and the launch remediation", async () => {
    const plan = UiPlanSchema.parse({
      base_urls: { web: "http://web:3000" },
      artifacts_dir: dir,
      items: [{ phase: "actions", action_index: 0, action: { steps: [{ action: "goto", url: "/x" }] } }],
    });
    const result = await executePlan(plan, { launcher: crashingLauncher() });
    expect(result.infra.browser_available).toBe(false);
    const error = result.infra.errors.find((e) => e.startsWith("browser_unavailable: chromium:"));
    expect(error).toBeDefined();
    expect(error).toContain("Read-only file system");
    expect(error).toContain("Failed to create the profile directory");
    expect(error).not.toMatch(/Running in headless mode/i);
    expect(error).toMatch(/remediation: the browser executable is present but did not start/);
    expect(error).not.toContain("browsers are never installed on the host");
  });

  test("[FR-23] [FP-07] a missing executable keeps the image remediation", async () => {
    const plan = UiPlanSchema.parse({
      base_urls: { web: "http://web:3000" },
      artifacts_dir: dir,
      items: [{ phase: "actions", action_index: 0, action: { browser: "webkit", steps: [{ action: "goto", url: "/x" }] } }],
    });
    const result = await executePlan(plan, { launcher: fakeLauncher({ unavailable: ["webkit"] }) });
    expect(result.infra.errors[0]).toMatch(/^browser_unavailable: webkit: .*remediation: run the plan inside the bugclone\/browser-runner image/);
  });
});
