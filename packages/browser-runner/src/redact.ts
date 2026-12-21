// SPDX-License-Identifier: Apache-2.0
/**
 * Redaction helpers for everything the runner writes about the page (TH-05, TH-13): URLs in
 * observations, console messages, failed requests and error messages. The sandbox only holds
 * synthetic data, but pages may still echo tokens injected for synthetic actors, so URLs and free
 * text are scrubbed before they reach `ui-result.json`.
 */

const SECRET_KEY_RE =
  /(^|[_\-.])(access[_-]?token|refresh[_-]?token|id[_-]?token|token|auth|authorization|api[_-]?key|apikey|key|secret|client[_-]?secret|password|passwd|pwd|pass|session|sessionid|sid|jwt|bearer|signature|sig|code|otp|credential|credentials|private)([_\-.]|$)/i;
const EMAIL_RE = /[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}/g;
const EMAIL_ONE_RE = /[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}/;
const JWT_RE = /\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b/g;
const BEARER_RE = /\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{8,}/gi;
const LONG_HEX_RE = /\b[0-9a-fA-F]{32,}\b/g;
const HIGH_ENTROPY_RE = /\b(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}\b/g;
const KV_SECRET_RE =
  /\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?token|authorization|session[_-]?id)\b(\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;&"']+)/gi;
const URL_IN_TEXT_RE = /\b(?:https?|wss?):\/\/[^\s"'<>()]+/gi;

export const REDACTED = "REDACTED";

function looksSecretValue(value: string): boolean {
  if (value.length >= 32 && /^[A-Za-z0-9_\-.~+/=]+$/.test(value) && /[0-9]/.test(value) && /[A-Za-z]/.test(value)) {
    return true;
  }
  return /^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\./.test(value);
}

/** True when a query/form key name indicates a credential or secret. */
export function isSecretKey(key: string): boolean {
  return SECRET_KEY_RE.test(key);
}

/**
 * Remove userinfo and fragment, replace values of secret-looking query parameters and
 * high-entropy path segments. Non-URL input is returned scrubbed as free text.
 */
export function redactUrl(raw: string): string {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return redactText(raw);
  }
  if (u.protocol === "data:") {
    const comma = raw.indexOf(",");
    return `${raw.slice(0, comma >= 0 ? Math.min(comma, 60) : 60)},${REDACTED}`;
  }
  if (u.protocol === "blob:" || u.protocol === "about:") {
    return u.protocol === "about:" ? raw.split("#")[0] ?? raw : "blob:" + REDACTED;
  }
  u.username = "";
  u.password = "";
  u.hash = "";
  const params = new URLSearchParams(u.search);
  const out = new URLSearchParams();
  for (const [key, value] of params) {
    if (isSecretKey(key) || looksSecretValue(value)) {
      out.append(key, REDACTED);
    } else {
      out.append(key, redactText(value));
    }
  }
  u.search = out.toString();
  const segments = u.pathname.split("/").map((seg) => {
    let decoded = seg;
    try {
      decoded = decodeURIComponent(seg);
    } catch {
      /* keep raw segment */
    }
    if (looksSecretValue(decoded) || /^[0-9a-fA-F]{32,}$/.test(decoded)) {
      return REDACTED;
    }
    if (EMAIL_ONE_RE.test(decoded)) {
      return REDACTED;
    }
    return seg;
  });
  u.pathname = segments.join("/");
  return u.toString();
}

/** Scrub free text (console messages, dialog text, error messages). */
export function redactText(text: string): string {
  return text
    .replace(URL_IN_TEXT_RE, (m) => redactUrl(m))
    .replace(BEARER_RE, (_m, scheme: string) => `${scheme} ${REDACTED}`)
    .replace(JWT_RE, REDACTED)
    .replace(KV_SECRET_RE, (_m, k: string, sep: string) => `${k}${sep}${REDACTED}`)
    .replace(EMAIL_RE, "[email]")
    .replace(LONG_HEX_RE, REDACTED)
    .replace(HIGH_ENTROPY_RE, REDACTED);
}

export function truncate(text: string, max: number): { text: string; truncated: boolean } {
  if (text.length <= max) {
    return { text, truncated: false };
  }
  return { text: text.slice(0, Math.max(0, max - 1)) + "…", truncated: true };
}

/**
 * Turn an arbitrary thrown value into a short, single-line, redacted message. Playwright errors
 * carry multi-line call logs; only the first line is kept.
 */
export function sanitizeErrorMessage(err: unknown, max = 300): string {
  let message: string;
  if (err instanceof Error) {
    message = err.message || err.name;
  } else if (typeof err === "string") {
    message = err;
  } else {
    message = "unknown error";
  }
  // Strip ANSI colour codes Playwright adds to some messages.
  // eslint-disable-next-line no-control-regex
  message = message.replace(/\u001b\[[0-9;]*m/g, "");
  const firstLine = message.split(/\r?\n/).find((l) => l.trim().length > 0) ?? "error";
  return truncate(redactText(firstLine.trim()), max).text;
}
