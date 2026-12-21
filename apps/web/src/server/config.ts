// SPDX-License-Identifier: Apache-2.0
/**
 * Server-only runtime configuration. Read on every request (never inlined at build time) so one
 * standalone build can be pointed at any API through environment variables.
 */

export const DEFAULT_API_URL = "http://127.0.0.1:7460";
export const API_BASE_PATH = "/api/v1";

export type OidcTokenKind = "access_token" | "id_token";

export interface OidcConfig {
  issuer: string;
  clientId: string;
  clientSecret: string | null;
  scopes: string;
  tokenKind: OidcTokenKind;
  publicUrl: string | null;
}

export interface WebConfig {
  /** Upstream API origin (+ optional path prefix) without trailing slash. */
  apiUrl: string;
  /** `apiUrl` + `/api/v1`. */
  apiBase: string;
  oidc: OidcConfig | null;
  forceSecureCookies: boolean;
}

export class ConfigError extends Error {
  override name = "ConfigError";
}

type Env = Record<string, string | undefined>;

function parseHttpUrl(raw: string, variable: string): string {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new ConfigError(`${variable} is not a valid URL`);
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new ConfigError(`${variable} must use http or https`);
  }
  if (url.username || url.password) {
    throw new ConfigError(`${variable} must not embed credentials`);
  }
  url.search = "";
  url.hash = "";
  return url.toString().replace(/\/+$/, "");
}

function truthy(value: string | undefined): boolean {
  return value !== undefined && ["1", "true", "yes", "on"].includes(value.trim().toLowerCase());
}

export function readOidcConfig(env: Env): OidcConfig | null {
  const issuer = env.BUGCLONE_OIDC_ISSUER?.trim();
  const clientId = env.BUGCLONE_WEB_OIDC_CLIENT_ID?.trim();
  if (!issuer || !clientId) return null;
  const tokenKind = env.BUGCLONE_WEB_OIDC_TOKEN?.trim() === "id_token" ? "id_token" : "access_token";
  const publicUrl = env.BUGCLONE_WEB_PUBLIC_URL?.trim();
  return {
    issuer: parseHttpUrl(issuer, "BUGCLONE_OIDC_ISSUER"),
    clientId,
    clientSecret: env.BUGCLONE_WEB_OIDC_CLIENT_SECRET?.trim() || null,
    scopes: env.BUGCLONE_WEB_OIDC_SCOPES?.trim() || "openid profile email",
    tokenKind,
    publicUrl: publicUrl ? parseHttpUrl(publicUrl, "BUGCLONE_WEB_PUBLIC_URL") : null,
  };
}

export function getConfig(env: Env = process.env): WebConfig {
  const apiUrl = parseHttpUrl(env.BUGCLONE_API_URL?.trim() || DEFAULT_API_URL, "BUGCLONE_API_URL");
  return {
    apiUrl,
    apiBase: `${apiUrl}${API_BASE_PATH}`,
    oidc: readOidcConfig(env),
    forceSecureCookies: truthy(env.BUGCLONE_WEB_SECURE_COOKIES),
  };
}
