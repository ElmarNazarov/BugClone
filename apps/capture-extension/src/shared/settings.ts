// SPDX-License-Identifier: Apache-2.0
/**
 * Upload settings (options page). The API token lives only in `chrome.storage.local` of this
 * extension; the extension requests host permission for exactly the configured API origin.
 */
import { DEFAULT_SETTINGS, type Settings } from "./types.js";

export interface SettingsValidation {
  ok: boolean;
  errors: Partial<Record<keyof Settings, string>>;
  settings: Settings;
  /** Host-permission pattern for the API origin, e.g. `https://bugclone.example/*`. */
  apiOriginPattern: string | null;
}

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

export function normalizeApiBaseUrl(raw: string): { url: string; origin: string } | string {
  let u: URL;
  try {
    u = new URL(raw.trim());
  } catch {
    return "enter an absolute URL such as http://127.0.0.1:7460";
  }
  if (u.protocol !== "https:" && u.protocol !== "http:") return "only http(s) URLs are supported";
  if (u.username || u.password) return "credentials in the URL are not allowed; use the token field";
  if (u.protocol === "http:" && !LOOPBACK.has(u.hostname)) {
    return "plain http is only allowed for a local API (localhost / 127.0.0.1); use https";
  }
  if (u.search || u.hash) return "the API URL must not contain a query or fragment";
  const path = u.pathname.replace(/\/+$/, "").replace(/\/api\/v1$/, "");
  return { url: `${u.origin}${path}`, origin: u.origin };
}

const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_\-:.]{0,127}$/;

export function validateSettings(input: Partial<Settings>): SettingsValidation {
  const s: Settings = { ...DEFAULT_SETTINGS, ...input };
  const errors: SettingsValidation["errors"] = {};
  let apiOriginPattern: string | null = null;
  s.api_base_url = (s.api_base_url ?? "").trim();
  s.project_id = (s.project_id ?? "").trim();
  s.case_id = (s.case_id ?? "").trim();
  s.api_token = (s.api_token ?? "").trim();
  if (s.api_base_url) {
    const n = normalizeApiBaseUrl(s.api_base_url);
    if (typeof n === "string") {
      errors.api_base_url = n;
    } else {
      s.api_base_url = n.url;
      apiOriginPattern = `${n.origin}/*`;
    }
    if (!s.project_id) errors.project_id = "a project id is required for uploads";
    if (!s.api_token) errors.api_token = "an API token is required for uploads";
  }
  if (s.project_id && !ID_RE.test(s.project_id)) errors.project_id = "invalid project id";
  if (s.case_id && !ID_RE.test(s.case_id)) errors.case_id = "invalid case id";
  if (/\s/.test(s.api_token)) errors.api_token = "the token must not contain whitespace";
  const ttl = Number(s.session_ttl_minutes);
  if (!Number.isInteger(ttl) || ttl < 5 || ttl > 240) {
    errors.session_ttl_minutes = "between 5 and 240 minutes";
  } else {
    s.session_ttl_minutes = ttl;
  }
  s.capture_json_shape = Boolean(s.capture_json_shape);
  return { ok: Object.keys(errors).length === 0, errors, settings: s, apiOriginPattern };
}

export function uploadConfigured(s: Settings): boolean {
  return Boolean(s.api_base_url && s.api_token && s.project_id);
}
