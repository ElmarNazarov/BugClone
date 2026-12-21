// SPDX-License-Identifier: Apache-2.0
/**
 * MV3 manifests for both targets, generated at build time. Minimal permissions:
 *  - `activeTab`  : screenshot of / access to the tab the user is looking at when they click the action;
 *  - `scripting`  : inject the recorder only into the tab the user started recording in;
 *  - `storage`    : in-memory session buffer + settings;
 *  - `alarms`     : periodic sweep that purges capture buffers after their TTL (FP-08).
 * No content scripts are declared: nothing runs on any page until the user starts a recording.
 * Host access is optional and requested per origin at runtime (the recorded origin, and the
 * configured BugClone API origin for uploads).
 */

export type Target = "chromium" | "firefox";

export const EXTENSION_NAME = "BugClone Capture";
export const GECKO_ID = "capture-extension@bugclone.dev";

export interface Manifest {
  manifest_version: 3;
  name: string;
  version: string;
  description: string;
  [key: string]: unknown;
}

const ICONS = { "16": "icons/icon-16.png", "32": "icons/icon-32.png", "48": "icons/icon-48.png", "128": "icons/icon-128.png" };

export function buildManifest(target: Target, version: string): Manifest {
  const base: Manifest = {
    manifest_version: 3,
    name: EXTENSION_NAME,
    version,
    description: "Opt-in bug capture for BugClone: records redacted steps, console errors and request summaries of one tab.",
    icons: ICONS,
    action: { default_title: "BugClone Capture", default_popup: "popup.html", default_icon: ICONS },
    permissions: ["activeTab", "alarms", "scripting", "storage"],
    optional_host_permissions: ["http://*/*", "https://*/*"],
    options_ui: { page: "options.html", open_in_tab: true },
    incognito: "not_allowed",
    content_security_policy: {
      extension_pages: "script-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'",
    },
  };
  if (target === "chromium") {
    return {
      ...base,
      minimum_chrome_version: "121",
      background: { service_worker: "background.js" },
    };
  }
  return {
    ...base,
    background: { scripts: ["background.js"] },
    browser_specific_settings: {
      // 140 (ESR) / 142 (Android): first versions with built-in data collection consent
      gecko: {
        id: GECKO_ID,
        strict_min_version: "140.0",
        data_collection_permissions: {
          required: ["none"],
          optional: ["websiteActivity", "websiteContent"],
        },
      },
      gecko_android: { strict_min_version: "142.0" },
    },
  };
}
