// SPDX-License-Identifier: Apache-2.0
/**
 * Browser launching through playwright-core (never downloads browsers; inside the image the
 * Playwright-matched builds live in PLAYWRIGHT_BROWSERS_PATH=/ms-playwright).
 */
import { existsSync } from "node:fs";
import { mkdir } from "node:fs/promises";

import type { Browser } from "playwright-core";

import { BROWSER_NAMES, PLAYWRIGHT_VERSION, type BrowserName } from "./contract.js";
import { checkEngineVersion, fontProfile } from "./engines.js";
import { launchOptionsFor, type DeviceDescriptor } from "./profile.js";
import { sanitizeErrorMessage } from "./redact.js";

export interface LaunchedBrowser {
  browser: Browser;
  version: string;
}

export interface BrowserLauncher {
  launch(name: BrowserName, timeoutMs: number): Promise<LaunchedBrowser>;
  devices(): Promise<Record<string, DeviceDescriptor>>;
}

type PlaywrightModule = typeof import("playwright-core");

let cached: PlaywrightModule | null = null;

async function loadPlaywright(): Promise<PlaywrightModule> {
  cached ??= await import("playwright-core");
  return cached;
}

export const BROWSER_REMEDIATION =
  `run the plan inside the bugclone/browser-runner image (Playwright ${PLAYWRIGHT_VERSION} browsers in /ms-playwright); ` +
  "browsers are never installed on the host by BugClone";

export const LAUNCH_REMEDIATION =
  "the browser executable is present but did not start: give the container a writable tmpfs at /tmp " +
  "(HOME points there in the image), at least 1 GiB of memory, and keep the default seccomp profile";

/**
 * Playwright launch errors carry the useful cause in the browser's stderr ("Browser logs"); keep the
 * first line plus up to two distinct stderr lines, redacted and bounded.
 */
export function summarizeLaunchError(err: unknown): string {
  const head = sanitizeErrorMessage(err);
  const raw = err instanceof Error ? err.message : "";
  const lines = raw
    .split(/\r?\n/)
    .map((l) => l.replace(/^\s*-\s*/, "").trim())
    .filter((l) => /\[err\]/.test(l) && !/running in headless mode/i.test(l))
    .map((l) => l.replace(/^\[pid=\d+\]\[err\]\s*/, ""));
  const unique = [...new Set(lines)].slice(-2).map((l) => sanitizeErrorMessage(l, 160));
  return unique.length ? `${head} (${unique.join("; ")})` : head;
}

/**
 * The image points HOME into the /tmp tmpfs, which starts empty on every run (read-only root
 * filesystem). Firefox and WebKit write profile state below HOME, so create it before a launch.
 */
export async function ensureHome(home: string | undefined = process.env.HOME): Promise<void> {
  if (!home || existsSync(home)) return;
  await mkdir(home, { recursive: true, mode: 0o700 }).catch(() => undefined);
}

export function createPlaywrightLauncher(): BrowserLauncher {
  return {
    async launch(name: BrowserName, timeoutMs: number): Promise<LaunchedBrowser> {
      await ensureHome();
      const pw = await loadPlaywright();
      const browser = await pw[name].launch({ ...launchOptionsFor(name), timeout: timeoutMs });
      return { browser, version: browser.version() };
    },
    async devices(): Promise<Record<string, DeviceDescriptor>> {
      const pw = await loadPlaywright();
      return pw.devices as Record<string, DeviceDescriptor>;
    },
  };
}

export interface ProbeEntry {
  browser: BrowserName;
  available: boolean;
  version: string | null;
  /** The engine build pinned by playwright-core (see engines.ts). */
  expected_version: string;
  /** `null` when the engine did not launch. */
  version_matches: boolean | null;
  executable_present: boolean;
  error: string | null;
  remediation: string | null;
}

export interface ProbeReport {
  runner: string;
  playwright_version: string;
  /** The fixed font configuration installed in the image, `null` without it. */
  font_profile: string | null;
  browsers: ProbeEntry[];
}

type ProbeFields = Omit<ProbeEntry, "expected_version" | "version_matches">;

function probeEntry(fields: ProbeFields): ProbeEntry {
  const pin = checkEngineVersion(fields.browser, fields.version);
  return { ...fields, expected_version: pin.expected, version_matches: pin.matches };
}

/** Capability probe used by the runner launcher's preflight (`node dist/cli.js --probe`). */
export async function probeBrowsers(opts: { launch: boolean; timeoutMs?: number } = { launch: true }): Promise<ProbeReport> {
  const entries: ProbeEntry[] = [];
  let pw: PlaywrightModule | null = null;
  let loadError: string | null = null;
  try {
    pw = await loadPlaywright();
  } catch (err) {
    loadError = sanitizeErrorMessage(err);
  }
  for (const name of BROWSER_NAMES) {
    if (!pw) {
      entries.push(
        probeEntry({
          browser: name,
          available: false,
          version: null,
          executable_present: false,
          error: `playwright_unavailable: ${loadError ?? "unknown"}`,
          remediation: BROWSER_REMEDIATION,
        }),
      );
      continue;
    }
    let executablePresent = false;
    try {
      executablePresent = existsSync(pw[name].executablePath());
    } catch {
      executablePresent = false;
    }
    if (!executablePresent) {
      entries.push(
        probeEntry({
          browser: name,
          available: false,
          version: null,
          executable_present: false,
          error: "browser_unavailable: executable not installed",
          remediation: BROWSER_REMEDIATION,
        }),
      );
      continue;
    }
    if (!opts.launch) {
      entries.push(
        probeEntry({ browser: name, available: true, version: null, executable_present: true, error: null, remediation: null }),
      );
      continue;
    }
    try {
      const browser = await pw[name].launch({ ...launchOptionsFor(name), timeout: opts.timeoutMs ?? 60_000 });
      const version = browser.version();
      await browser.close();
      entries.push(
        probeEntry({ browser: name, available: true, version, executable_present: true, error: null, remediation: null }),
      );
    } catch (err) {
      entries.push(
        probeEntry({
          browser: name,
          available: false,
          version: null,
          executable_present: true,
          error: `browser_launch_failed: ${summarizeLaunchError(err)}`,
          remediation: LAUNCH_REMEDIATION,
        }),
      );
    }
  }
  return {
    runner: "@bugclone/browser-runner",
    playwright_version: PLAYWRIGHT_VERSION,
    font_profile: fontProfile(),
    browsers: entries,
  };
}
