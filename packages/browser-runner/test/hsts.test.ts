// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { UiPlanSchema } from "../src/contract.js";
import { executePlan } from "../src/executor.js";
import { POLICY_DIR_ENV, POLICY_FILE, hstsHint, singleLabelHosts, writeChromiumHstsPolicy } from "../src/hsts.js";
import { launchOptionsFor } from "../src/profile.js";
import { fakeLauncher } from "./fakes.js";

let dir: string;
beforeEach(() => {
  dir = mkdtempSync(path.join(os.tmpdir(), "bctest-hsts-"));
});
afterEach(() => {
  delete process.env[POLICY_DIR_ENV];
  rmSync(dir, { recursive: true, force: true });
});

describe("FP-07 sandbox hosts on HSTS-preloaded TLDs (e.g. `web`) stay plain HTTP", () => {
  test("only single-label DNS names are exempted", () => {
    expect(
      singleLabelHosts([
        "http://web:3000",
        "http://app:80/x",
        "http://api.internal:80",
        "http://127.0.0.1:8080",
        "http://localhost:1",
        "http://[::1]:3",
        "not a url",
        "http://web:4000",
      ]),
    ).toEqual(["app", "web"]);
  });

  test("policy is written only when the image provides a policy directory", async () => {
    expect(await writeChromiumHstsPolicy(["web"], {})).toEqual({ written: false, path: null, hosts: ["web"] });
    const res = await writeChromiumHstsPolicy(["web"], { [POLICY_DIR_ENV]: path.join(dir, "policies") });
    expect(res.written).toBe(true);
    const policy = JSON.parse(readFileSync(path.join(dir, "policies", POLICY_FILE), "utf8"));
    expect(policy).toEqual({ HSTSPolicyBypassList: ["web"] });
  });

  test("engines: chromium uses the full build (policies honoured), firefox disables the preload list", () => {
    expect(launchOptionsFor("chromium").channel).toBe("chromium");
    expect(launchOptionsFor("firefox").firefoxUserPrefs).toEqual({ "network.stricttransportsecurity.preloadlist": false });
    expect(launchOptionsFor("webkit").channel).toBeUndefined();
  });

  test("TLS failures on plain-http single-label hosts carry an explanatory hint", () => {
    expect(hstsHint("http://web:3000/x", "net::ERR_SSL_PROTOCOL_ERROR")).toContain("HSTS preload list");
    expect(hstsHint("http://web.internal:3000/x", "net::ERR_SSL_PROTOCOL_ERROR")).toBeNull();
    expect(hstsHint("https://web:3000/x", "net::ERR_SSL_PROTOCOL_ERROR")).toBeNull();
    expect(hstsHint("http://web:3000/x", "net::ERR_CONNECTION_REFUSED")).toBeNull();
  });

  test("executor writes the policy before launching chromium and explains TLS navigation failures", async () => {
    process.env[POLICY_DIR_ENV] = path.join(dir, "managed");
    const launcher = fakeLauncher({
      setup: (p) => {
        p.gotoThrows = new Error("page.goto: net::ERR_SSL_PROTOCOL_ERROR at http://web:3000/x");
      },
    });
    const plan = UiPlanSchema.parse({
      base_urls: { web: "http://web:3000" },
      artifacts_dir: dir,
      items: [{ phase: "actions", action_index: 0, action: { steps: [{ action: "goto", url: "/x" }] } }],
    });
    const result = await executePlan(plan, { launcher });
    expect(JSON.parse(readFileSync(path.join(dir, "managed", POLICY_FILE), "utf8"))).toEqual({ HSTSPolicyBypassList: ["web"] });
    expect(result.notes.join(" ")).toContain("HSTS preload bypass policy applied for sandbox hosts web");
    expect(result.observations[0]!.error).toMatch(/^navigation_failed: .*HSTS preload list/);
  });
});
