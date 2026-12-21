// SPDX-License-Identifier: Apache-2.0
/**
 * Client configuration (implementation guide §4), mirroring the Python SDK:
 *
 * - `BUGCLONE_API_URL` (default `http://127.0.0.1:7460`)
 * - `BUGCLONE_TOKEN` or the file `{BUGCLONE_HOME}/token` (written by `bugclone init`)
 * - `BUGCLONE_HOME` (default `~/.bugclone`)
 * - `BUGCLONE_ALLOW_INSECURE_HTTP=1` permits plain HTTP to non-loopback hosts
 *
 * Environment and file lookups only happen in Node-like runtimes.
 */
import { ValidationFailedError } from "./errors.js";

export const DEFAULT_API_URL = "http://127.0.0.1:7460";
export const API_PREFIX = "/api/v1";
export const MAX_TOKEN_FILE_BYTES = 64 * 1024;
const TRUE_VALUES = new Set(["1", "true", "yes", "on"]);

export function env(name: string): string | undefined {
  const proc = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process;
  const value = proc?.env?.[name];
  return value === undefined || value.trim() === "" ? undefined : value;
}

/** True in a browser-like runtime (a DOM with `window` and `document`). */
export function isBrowserRuntime(): boolean {
  const g = globalThis as { window?: unknown; document?: unknown };
  return typeof g.window !== "undefined" && typeof g.document !== "undefined";
}

/** `value` without trailing `/` characters (a loop, not a regex: linear on long slash runs). */
function stripTrailingSlashes(value: string): string {
  let end = value.length;
  while (end > 0 && value.charCodeAt(end - 1) === 0x2f) end -= 1;
  return value.slice(0, end);
}

/** API origin without trailing slash and without the `/api/v1` prefix. */
export function resolveApiUrl(explicit?: string): string {
  let url = stripTrailingSlashes((explicit ?? env("BUGCLONE_API_URL") ?? DEFAULT_API_URL).trim());
  if (url.endsWith(API_PREFIX)) url = url.slice(0, -API_PREFIX.length);
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new ValidationFailedError("API URL must be an absolute http(s) URL");
  }
  if ((parsed.protocol !== "http:" && parsed.protocol !== "https:") || !parsed.hostname) {
    throw new ValidationFailedError("API URL must be an absolute http(s) URL");
  }
  if (parsed.username || parsed.password) throw new ValidationFailedError("API URL must not embed credentials");
  if (parsed.search || parsed.hash || url.includes("?") || url.includes("#")) {
    throw new ValidationFailedError("API URL must not contain a query or fragment");
  }
  return url;
}

/**
 * Make an API-issued link absolute against the API origin `baseUrl` (as returned by `resolveApiUrl`).
 * The API serves download links as server-relative paths that already include `/api/v1`. Absolute
 * links are accepted only for the API's own origin: a link is a bearer capability and is never
 * followed to another host.
 */
export function resolveLink(baseUrl: string, url: string): string {
  if (/^[a-z][a-z0-9+.-]*:/iu.test(url) || url.startsWith("//")) {
    let target: URL;
    try {
      target = new URL(url, baseUrl);
    } catch {
      throw new ValidationFailedError("link is not a valid URL");
    }
    if (target.origin !== new URL(baseUrl).origin) {
      throw new ValidationFailedError("link points to another origin; refusing to follow it");
    }
    return target.toString();
  }
  if (!url.startsWith("/")) throw new ValidationFailedError("link must be an absolute path on the API origin");
  return stripTrailingSlashes(baseUrl) + url;
}

/** `{BUGCLONE_HOME}`: explicit value, then the environment, then `~/.bugclone`. */
export async function bugcloneHome(explicit?: string): Promise<string | undefined> {
  if (explicit) return explicit;
  const fromEnv = env("BUGCLONE_HOME");
  if (fromEnv) return fromEnv;
  try {
    const os = await import("node:os");
    const path = await import("node:path");
    return path.join(os.homedir(), ".bugclone");
  } catch {
    return undefined;
  }
}

/** Read `{home}/token` (Node only); undefined when missing, oversized or unreadable. */
export async function readTokenFile(home: string): Promise<string | undefined> {
  try {
    const fs = await import("node:fs/promises");
    const path = await import("node:path");
    // One handle for the type check, the size check and the read: no window to swap the file.
    const handle = await fs.open(path.join(home, "token"), "r");
    try {
      const info = await handle.stat();
      if (!info.isFile() || info.size > MAX_TOKEN_FILE_BYTES) return undefined;
      const buffer = new Uint8Array(MAX_TOKEN_FILE_BYTES + 1);
      let length = 0;
      while (length < buffer.length) {
        const { bytesRead } = await handle.read(buffer, length, buffer.length - length, length);
        if (bytesRead === 0) break;
        length += bytesRead;
      }
      if (length > MAX_TOKEN_FILE_BYTES) return undefined;
      const token = new TextDecoder().decode(buffer.subarray(0, length)).trim();
      return token || undefined;
    } finally {
      await handle.close();
    }
  } catch {
    return undefined;
  }
}

/** Token precedence: explicit argument, `BUGCLONE_TOKEN`, then `{BUGCLONE_HOME}/token`. */
export async function resolveToken(explicit?: string | null, home?: string): Promise<string | undefined> {
  if (explicit !== undefined && explicit !== null) return explicit.trim() || undefined;
  const fromEnv = env("BUGCLONE_TOKEN");
  if (fromEnv) return fromEnv.trim();
  if (isBrowserRuntime()) return undefined;
  const dir = await bugcloneHome(home);
  return dir === undefined ? undefined : readTokenFile(dir);
}

export function isLoopbackHost(host: string): boolean {
  const h = host.toLowerCase().replace(/^\[|\]$/gu, "");
  if (h === "localhost" || h === "localhost.localdomain" || h.endsWith(".localhost")) return true;
  if (h === "::1" || h === "0:0:0:0:0:0:0:1") return true;
  if (/^::ffff:127\./u.test(h)) return true;
  const parts = h.split(".");
  return parts.length === 4 && parts[0] === "127" && parts.every((p) => /^\d{1,3}$/u.test(p) && Number(p) <= 255);
}

export function insecureHttpAllowed(explicit?: boolean): boolean {
  if (explicit !== undefined) return explicit;
  return TRUE_VALUES.has((env("BUGCLONE_ALLOW_INSECURE_HTTP") ?? "").trim().toLowerCase());
}

/** Refuse plain HTTP to non-loopback hosts unless explicitly allowed (FR-47, NFR-25). */
export function checkTransportSecurity(url: string, allowInsecureHttp?: boolean): void {
  const parsed = new URL(url);
  if (parsed.protocol === "http:" && !isLoopbackHost(parsed.hostname) && !insecureHttpAllowed(allowInsecureHttp)) {
    throw new ValidationFailedError(
      "refusing plain HTTP to a non-loopback API host; use https:// or set BUGCLONE_ALLOW_INSECURE_HTTP=1 " +
        "for a trusted private network",
    );
  }
}
