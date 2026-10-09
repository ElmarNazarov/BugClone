/**
 * Artifact downloads (§10.1 "bounded approved download, short-lived route, no external URL").
 * The API returns a signed short-lived link (DownloadLinkOut). It is rewritten to the same-origin
 * proxy; links pointing anywhere other than the API download route are refused.
 */
import { PROXY_PREFIX } from "@/lib/api/client";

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
