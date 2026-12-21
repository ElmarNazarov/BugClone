// SPDX-License-Identifier: Apache-2.0
/**
 * Deterministic browser-context settings (FP-07): fixed locale and timezone, reduced motion,
 * light colour scheme, blocked service workers, no downloads, no granted permissions, CSS-pixel
 * screenshots. Everything a run used is echoed in `ui-result.json` `sessions[]` so that a
 * browser-specific defect is reported with the exact profile it was observed under.
 */
import type { BrowserContextOptions } from "playwright-core";

import type { ActorCredentials, BrowserName, BrowserProfile, SessionRecord, UiAction } from "./contract.js";

export interface DeviceDescriptor {
  userAgent?: string;
  viewport?: { width: number; height: number };
  deviceScaleFactor?: number;
  isMobile?: boolean;
  hasTouch?: boolean;
}

export interface ContextPlan {
  options: BrowserContextOptions;
  session: SessionRecord;
  notes: string[];
}

export function sessionKey(action: UiAction): string {
  return `${action.browser}|${action.viewport[0]}x${action.viewport[1]}|${action.actor ?? ""}`;
}

export function buildContextOptions(
  action: UiAction,
  profile: BrowserProfile,
  actor: ActorCredentials | null,
  devices: Record<string, DeviceDescriptor>,
  browserVersion: string | null,
): ContextPlan {
  const notes: string[] = [];
  let descriptor: DeviceDescriptor = {};
  if (profile.device) {
    const found = devices[profile.device];
    if (found) {
      descriptor = found;
    } else {
      notes.push(`unknown device descriptor ${JSON.stringify(profile.device.slice(0, 60))}; using desktop defaults`);
    }
  }
  let isMobile = profile.is_mobile ?? descriptor.isMobile ?? false;
  if (isMobile && action.browser === "firefox") {
    // Playwright does not support isMobile emulation in Firefox; never claim mobile emulation there.
    notes.push("isMobile emulation is not supported by Firefox; ran as desktop viewport");
    isMobile = false;
  }
  const options: BrowserContextOptions = {
    viewport: { width: action.viewport[0], height: action.viewport[1] },
    screen: { width: action.viewport[0], height: action.viewport[1] },
    deviceScaleFactor: profile.device_scale_factor ?? descriptor.deviceScaleFactor ?? 1,
    isMobile,
    hasTouch: profile.has_touch ?? descriptor.hasTouch ?? false,
    locale: profile.locale,
    timezoneId: profile.timezone_id,
    colorScheme: profile.color_scheme,
    reducedMotion: profile.reduced_motion,
    forcedColors: profile.forced_colors,
    serviceWorkers: "block",
    acceptDownloads: false,
    ignoreHTTPSErrors: profile.ignore_https_errors,
    javaScriptEnabled: true,
    bypassCSP: false,
    offline: false,
    permissions: [],
  };
  const ua = profile.user_agent ?? descriptor.userAgent;
  if (ua) {
    options.userAgent = ua;
  }
  if (actor) {
    if (Object.keys(actor.extra_http_headers).length > 0) {
      options.extraHTTPHeaders = { ...actor.extra_http_headers };
    }
    if (actor.http_credentials) {
      options.httpCredentials = { ...actor.http_credentials };
    }
  }
  const session: SessionRecord = {
    key: sessionKey(action),
    browser: action.browser,
    browser_version: browserVersion,
    viewport: [action.viewport[0], action.viewport[1]],
    actor: action.actor,
    locale: profile.locale,
    timezone_id: profile.timezone_id,
    color_scheme: profile.color_scheme,
    reduced_motion: profile.reduced_motion,
    device: profile.device && devices[profile.device] ? profile.device : null,
    is_mobile: isMobile,
    service_workers: "block",
  };
  return { options, session, notes };
}

export interface LaunchOptions {
  headless: true;
  args: string[];
  channel?: string;
  firefoxUserPrefs?: Record<string, string | number | boolean>;
}

/**
 * Launch options per engine.
 *
 * Sandbox service names are single-label hosts (`web`, `api`, `app`). Some of them are top-level
 * domains on the browsers' built-in HSTS preload lists (e.g. `web`, `app`, `dev`), which makes
 * Chromium and Firefox silently upgrade `http://web:3000` to HTTPS and fail. Firefox gets the
 * preload list disabled by pref; Chromium runs as the full Chrome-for-Testing build in new headless
 * mode (`channel: "chromium"`), which honours the managed `HSTSPolicyBypassList` policy written by
 * {@link writeChromiumHstsPolicy} (the headless shell ignores policies).
 */
export function launchOptionsFor(browser: BrowserName): LaunchOptions {
  if (browser === "chromium") {
    // /dev/shm is 64 MiB in default Docker containers; Chromium must not rely on it.
    return { headless: true, channel: "chromium", args: ["--disable-dev-shm-usage", "--disable-gpu", "--no-first-run"] };
  }
  if (browser === "firefox") {
    return { headless: true, args: [], firefoxUserPrefs: { "network.stricttransportsecurity.preloadlist": false } };
  }
  return { headless: true, args: [] };
}
