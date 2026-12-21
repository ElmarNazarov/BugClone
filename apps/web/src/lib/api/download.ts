// SPDX-License-Identifier: Apache-2.0
/**
 * Artifact downloads (§10.1 "bounded approved download, short-lived route, no external URL").
 *
 * `POST /artifacts/{id}/download-link` answers `DownloadLinkOut.url`, which is RELATIVE to the API
 * origin and already includes `/api/v1` (`/api/v1/artifacts/{id}/download?token=…`). Older or
 * reverse-proxied APIs may answer an absolute URL; both forms are accepted as long as they point at
 * the artifact download route. The UI resolves the link against its own same-origin proxy
 * (`/api/proxy/artifacts/{id}/download?token=…`), which forwards to `BUGCLONE_API_URL` server-side;
 * a link to any other route is refused.
 */
import { ApiError, PROXY_PREFIX, errorFromResponse } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";

const API_V1 = "/api/v1/";

export function proxiedDownloadHref(url: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(url, "http://api.invalid");
  } catch {
    return null;
  }
  const index = parsed.pathname.indexOf(API_V1);
  if (index < 0) return null;
  const rest = parsed.pathname.slice(index + API_V1.length);
  if (!/^artifacts\/[^/]+\/download$/.test(rest)) return null;
  return `${PROXY_PREFIX}/${rest}${parsed.search}`;
}

export interface ArtifactLink {
  /** Same-origin proxy href (contains the short-lived token; never logged or stored). */
  href: string;
  expiresAt: string;
}

/** Requests a short-lived link and resolves it to the same-origin proxy (throws ApiError, incl. APPROVAL_REQUIRED). */
export async function artifactLink(artifactId: string): Promise<ArtifactLink> {
  const link = await api.createDownloadLink(artifactId);
  const href = proxiedDownloadHref(link.url);
  if (!href) throw new ApiError(0, "UNEXPECTED_RESPONSE", "The API returned a download link outside the artifact download route.");
  return { href, expiresAt: link.expires_at };
}

export interface ArtifactText {
  text: string;
  truncated: boolean;
  bytes: number;
}

/**
 * Reads a text artifact (diff, log excerpt) through a short-lived link. At most `maxBytes` are
 * decoded; the rest is reported as truncated instead of being rendered.
 */
export async function fetchArtifactText(artifactId: string, maxBytes = 1024 * 1024): Promise<ArtifactText> {
  const { href } = await artifactLink(artifactId);
  let response: Response;
  try {
    response = await fetch(href, { credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", "The web server could not be reached.");
  }
  if (!response.ok) throw await errorFromResponse(response);
  const buffer = new Uint8Array(await response.arrayBuffer());
  const truncated = buffer.byteLength > maxBytes;
  const text = new TextDecoder("utf-8", { fatal: false }).decode(truncated ? buffer.slice(0, maxBytes) : buffer);
  return { text, truncated, bytes: buffer.byteLength };
}

/** Starts a browser download of a same-origin URL without exposing it to other windows. */
export function triggerDownload(href: string, filename?: string): void {
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.rel = "noopener";
  if (filename) anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}
