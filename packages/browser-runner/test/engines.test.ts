// SPDX-License-Identifier: Apache-2.0
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

import { describe, expect, test } from "vitest";

import { BROWSER_NAMES, PLAYWRIGHT_VERSION } from "../src/contract.js";
import { ENGINE_PINS, FONT_PROFILE, FONT_PROFILE_FILE, checkEngineVersion, fontProfile } from "../src/engines.js";

interface BrowsersJson {
  browsers: { name: string; revision: string; browserVersion?: string }[];
}

function installedPlaywright(): { version: string; browsers: BrowsersJson } {
  const require = createRequire(import.meta.url);
  const pkgFile = require.resolve("playwright-core/package.json");
  const pkg = JSON.parse(readFileSync(pkgFile, "utf8")) as { version: string };
  const browsers = JSON.parse(readFileSync(path.join(path.dirname(pkgFile), "browsers.json"), "utf8")) as BrowsersJson;
  return { version: pkg.version, browsers };
}

describe("FP-07 engine pins", () => {
  test("[FP-07] pins equal the builds of the installed playwright-core (no silent drift)", () => {
    const installed = installedPlaywright();
    expect(installed.version).toBe(PLAYWRIGHT_VERSION);
    for (const name of BROWSER_NAMES) {
      const entry = installed.browsers.browsers.find((b) => b.name === name);
      expect(entry, name).toBeDefined();
      expect(ENGINE_PINS[name]).toMatchObject({ version: entry!.browserVersion, revision: entry!.revision });
    }
  });

  test("[FP-07] the launched version is compared with the pin and a drift is described", () => {
    expect(checkEngineVersion("firefox", "162.0.1")).toEqual({
      expected: "162.0.1",
      actual: "162.0.1",
      matches: true,
      note: null,
    });
    const drift = checkEngineVersion("webkit", "26.4");
    expect(drift.matches).toBe(false);
    expect(drift.note).toContain("webkit 26.4 differs from the pin 27.2 of playwright-core 1.66.1");
    expect(checkEngineVersion("chromium", null)).toMatchObject({ matches: null, note: null, expected: "161.0.8219.4" });
  });

  test("[FP-07] the font profile is reported only where the fixed fontconfig file exists", () => {
    expect(fontProfile((file) => file === FONT_PROFILE_FILE)).toBe(FONT_PROFILE);
    expect(fontProfile(() => false)).toBeNull();
  });

  test("[FP-07] the image's fontconfig file pins the generic families", () => {
    // The repository copy on a host checkout; the installed copy inside the image's test stage.
    const candidates = [
      path.resolve(import.meta.dirname, "../../../infrastructure/runner-images/browser-runner/fonts.conf"),
      FONT_PROFILE_FILE,
    ];
    const file = candidates.find((candidate) => existsSync(candidate));
    expect(file, "fonts.conf is neither in the checkout nor installed").toBeDefined();
    const conf = readFileSync(file!, "utf8");
    for (const [generic, family] of [
      ["sans-serif", "Liberation Sans"],
      ["serif", "Liberation Serif"],
      ["monospace", "Liberation Mono"],
    ]) {
      expect(conf).toMatch(new RegExp(`<string>${generic}</string>[\\s\\S]*?<string>${family}</string>`));
    }
    expect(conf).toContain("hintnone");
  });
});
