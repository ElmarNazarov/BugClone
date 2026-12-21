// SPDX-License-Identifier: Apache-2.0
/**
 * HSTS-preload workaround for single-label sandbox hosts (see `launchOptionsFor`).
 *
 * Chrome for Testing reads managed policies from /etc/opt/chrome_for_testing/policies/managed. In
 * the bugclone/browser-runner image that directory is a symlink into the runner's writable HOME
 * (`BUGCLONE_CHROMIUM_POLICY_DIR`), so the runner can write a policy that exempts exactly the
 * plan's single-label service hosts before Chromium starts. Outside the image the variable is
 * unset, nothing is written and a navigation failure carries an explanatory hint instead.
 */
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

export const POLICY_DIR_ENV = "BUGCLONE_CHROMIUM_POLICY_DIR";
export const POLICY_FILE = "bugclone-sandbox-hsts.json";

/** Single-label hostnames (no dots, not IP literals, not localhost) of the given URLs, sorted. */
export function singleLabelHosts(urls: Iterable<string>): string[] {
  const hosts = new Set<string>();
  for (const raw of urls) {
    let host: string;
    try {
      host = new URL(raw).hostname.toLowerCase();
    } catch {
      continue;
    }
    if (!host || host.includes(".") || host.includes(":") || host === "localhost") continue;
    if (/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(host)) hosts.add(host);
  }
  return [...hosts].sort();
}

export interface PolicyWriteResult {
  written: boolean;
  path: string | null;
  hosts: string[];
}

export async function writeChromiumHstsPolicy(
  hosts: string[],
  env: NodeJS.ProcessEnv = process.env,
): Promise<PolicyWriteResult> {
  const dir = env[POLICY_DIR_ENV];
  if (!dir || hosts.length === 0) {
    return { written: false, path: null, hosts };
  }
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const file = path.join(dir, POLICY_FILE);
  await writeFile(file, JSON.stringify({ HSTSPolicyBypassList: hosts }, null, 2) + "\n", { mode: 0o600 });
  return { written: true, path: file, hosts };
}

/** Hint appended to TLS failures on plain-http navigations to single-label hosts. */
export function hstsHint(url: string, message: string): string | null {
  if (!/SSL_PROTOCOL_ERROR|SSL_ERROR|ERR_SSL|SEC_ERROR/i.test(message)) return null;
  let u: URL;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.protocol !== "http:" || u.hostname.includes(".")) return null;
  return (
    `host '${u.hostname}' is probably on the browser's built-in HSTS preload list (forced HTTPS); ` +
    "run inside the bugclone/browser-runner image (which exempts sandbox hosts) or use a dotted service alias"
  );
}
