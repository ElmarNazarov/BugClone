// SPDX-License-Identifier: Apache-2.0
/**
 * Engine pins and the fixed rendering profile (FP-07 cross-browser runs).
 *
 * Every engine build is pinned by the playwright-core version (`PLAYWRIGHT_VERSION`): Playwright
 * ships exactly one build per engine, listed in `playwright-core/browsers.json`. The pins below are
 * copied from that file for playwright-core 1.66.1. `test/engines.test.ts` fails when the installed
 * playwright-core reports anything else, so a version bump cannot drift silently. At run time the
 * launched version is compared with the pin; a mismatch is recorded as a note and in the probe
 * report (`version_matches: false`). It does not block the run, because the launched version is
 * always recorded next to the verdict.
 *
 * Screenshots are only comparable across runs and engines under one rendering profile: a fixed
 * viewport and device scale factor (the action's viewport, DSF 1), a fixed locale and timezone (the
 * context profile), and a fixed font configuration. The image installs
 * `infrastructure/runner-images/browser-runner/fonts.conf` as {@link FONT_PROFILE_FILE}. It maps
 * the generic families to the Liberation fonts and turns off hinting and sub-pixel anti-aliasing.
 * Hosts without that file report `font_profile: null`.
 */
import { existsSync } from "node:fs";

import { BROWSER_NAMES, PLAYWRIGHT_VERSION, type BrowserName } from "./contract.js";

export interface EnginePin {
  /** Exact engine version Playwright reports through `browser.version()`. */
  version: string;
  /** Playwright build revision of the engine (directory suffix under PLAYWRIGHT_BROWSERS_PATH). */
  revision: string;
  title: string;
}

export const ENGINE_PINS: Readonly<Record<BrowserName, EnginePin>> = Object.freeze({
  chromium: { version: "161.0.8219.4", revision: "1260", title: "Chrome for Testing" },
  firefox: { version: "162.0.1", revision: "1589", title: "Firefox" },
  webkit: { version: "27.2", revision: "2413", title: "WebKit" },
});

export const FONT_PROFILE_FILE = "/etc/fonts/conf.d/99-bugclone-fixed-fonts.conf";
export const FONT_PROFILE = "bugclone-fixed-fonts-v1";

export interface VersionCheck {
  expected: string;
  actual: string | null;
  /** `null` when the engine did not launch (nothing to compare). */
  matches: boolean | null;
  note: string | null;
}

export function checkEngineVersion(name: BrowserName, actual: string | null): VersionCheck {
  const expected = ENGINE_PINS[name].version;
  if (actual === null || actual === "") {
    return { expected, actual: null, matches: null, note: null };
  }
  if (actual === expected) {
    return { expected, actual, matches: true, note: null };
  }
  return {
    expected,
    actual,
    matches: false,
    note:
      `${name} ${actual.slice(0, 40)} differs from the pin ${expected} of playwright-core ${PLAYWRIGHT_VERSION}; ` +
      "the launched version is recorded, rebuild the browser-runner image to restore the pinned build",
  };
}

/** The fixed font profile installed in the image, or `null` when the host does not have it. */
export function fontProfile(exists: (file: string) => boolean = existsSync): string | null {
  return exists(FONT_PROFILE_FILE) ? FONT_PROFILE : null;
}

/** All pinned engine names (the probe reports exactly these). */
export function pinnedEngines(): readonly BrowserName[] {
  return BROWSER_NAMES;
}
