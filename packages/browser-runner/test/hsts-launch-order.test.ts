// SPDX-License-Identifier: Apache-2.0
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { UiPlanSchema, type BrowserName } from "../src/contract.js";
import { executePlan } from "../src/executor.js";
import { POLICY_DIR_ENV, POLICY_FILE } from "../src/hsts.js";
import { type BrowserLauncher } from "../src/launcher.js";
import { fakeLauncher } from "./fakes.js";

let dir: string;
beforeEach(() => {
  dir = mkdtempSync(path.join(os.tmpdir(), "bctest-hsts-order-"));
});
afterEach(() => {
  delete process.env[POLICY_DIR_ENV];
  rmSync(dir, { recursive: true, force: true });
});

/** Records, per launch, whether the managed HSTS policy was already on disk (Chromium reads it at start-up). */
function recordingLauncher(policyFile: string): BrowserLauncher & { seen: Array<[BrowserName, unknown]> } {
  const inner = fakeLauncher();
  const seen: Array<[BrowserName, unknown]> = [];
  return {
    seen,
    async launch(name, timeoutMs) {
      seen.push([name, existsSync(policyFile) ? JSON.parse(readFileSync(policyFile, "utf8")) : null]);
      return inner.launch(name, timeoutMs);
    },
    devices: () => inner.devices(),
  };
}

describe("single-label sandbox hosts stay on plain HTTP in Chromium", () => {
  // Regression for cb03268: `http://web:3000` was silently upgraded to HTTPS because `web` is an
  // HSTS-preloaded TLD; the runner now exempts the plan's single-label hosts before Chromium starts.
  test("[FP-07] [FR-23] the bypass policy lists the plan's single-label hosts before chromium launches", async () => {
    const policyDir = path.join(dir, "managed");
    process.env[POLICY_DIR_ENV] = policyDir;
    const launcher = recordingLauncher(path.join(policyDir, POLICY_FILE));
    const plan = UiPlanSchema.parse({
      base_urls: { web: "http://web:3000", admin: "http://admin.internal:8080" },
      allow_origins: ["http://app:4000"],
      artifacts_dir: dir,
      items: [{ phase: "actions", action_index: 0, action: { steps: [{ action: "goto", url: "/x" }] } }],
    });
    const result = await executePlan(plan, { launcher });
    expect(launcher.seen).toEqual([["chromium", { HSTSPolicyBypassList: ["app", "web"] }]]);
    expect(result.notes.join(" ")).toContain("HSTS preload bypass policy applied for sandbox hosts app, web");
  });
});
