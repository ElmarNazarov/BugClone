// SPDX-License-Identifier: Apache-2.0
/**
 * Redaction applied inside the page context, BEFORE anything is persisted or leaves the tab
 * (FT-07, TH-05, §12.2): secret query parameters are stripped, free text is masked (emails, long
 * numbers, tokens), cross-origin URLs are reduced to their origin, and sensitive input fields are
 * recognised so their events are never recorded.
 */

export type RedactionCounter = (kind: string, n?: number) => void;

const noop: RedactionCounter = () => undefined;

const SECRET_PARAM_RE =
  /(^|[_\-.])(access[_-]?token|refresh[_-]?token|id[_-]?token|token|auth|authorization|api[_-]?key|apikey|key|secret|client[_-]?secret|password|passwd|pwd|pass|session|sessionid|sid|jwt|bearer|signature|sig|code|otp|credential|credentials|private|state|nonce|ticket|hash)([_\-.]|$)/i;

const EMAIL_RE = /[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}/g;
const JWT_RE = /\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b/g;
const BEARER_RE = /\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{8,}/gi;
/**
 * Long numbers: 6+ contiguous digits (account/customer ids), or 9+ digits grouped by single spaces
 * or dashes (card and phone numbers). Dates like 2026-12-20 and prices like 1234.56 are kept.
 */
const NUMBER_CANDIDATE_RE = /(?<![A-Za-z0-9])\+?\d[\d -]{4,}\d(?![A-Za-z0-9])/g;

function isLongNumber(candidate: string): boolean {
  const digits = candidate.replace(/\D/g, "").length;
  const grouped = /[ -]/.test(candidate);
  if (/[ -]{2,}/.test(candidate)) return false;
  return grouped ? digits >= 9 : digits >= 6;
}
const TOKEN_RE = /\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{24,}\b/g;
const KV_SECRET_RE =
  /\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?token|authorization|session[_-]?id|otp|cvv|cvc)\b(\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;&"']+)/gi;
const URL_IN_TEXT_RE = /\b(?:https?|wss?):\/\/[^\s"'<>()]+/gi;

export function isSecretParam(name: string): boolean {
  return SECRET_PARAM_RE.test(name);
}

/** Mask PII and secrets in free text (DOM text, console messages, labels). */
export function maskText(text: string, count: RedactionCounter = noop): string {
  let out = text.replace(URL_IN_TEXT_RE, (m) => {
    const r = redactUrlForText(m, count);
    return r;
  });
  out = out.replace(BEARER_RE, (_m, scheme: string) => {
    count("token");
    return `${scheme} [token]`;
  });
  out = out.replace(JWT_RE, () => {
    count("token");
    return "[token]";
  });
  out = out.replace(KV_SECRET_RE, (_m, k: string, sep: string) => {
    count("secret_value");
    return `${k}${sep}[secret]`;
  });
  out = out.replace(EMAIL_RE, () => {
    count("email");
    return "[email]";
  });
  out = out.replace(NUMBER_CANDIDATE_RE, (m) => {
    if (!isLongNumber(m)) return m;
    count("long_number");
    return "[number]";
  });
  out = out.replace(TOKEN_RE, () => {
    count("token");
    return "[token]";
  });
  return out;
}

function redactUrlForText(raw: string, count: RedactionCounter): string {
  try {
    const u = new URL(raw);
    const params = [...new URLSearchParams(u.search).keys()];
    if (u.username || u.password) count("url_credentials");
    u.username = "";
    u.password = "";
    u.hash = "";
    const kept = new URLSearchParams();
    for (const key of params) {
      if (isSecretParam(key)) {
        count(`query_param:${key.toLowerCase().slice(0, 40)}`);
        continue;
      }
      kept.append(key, "[value]");
    }
    u.search = kept.toString();
    return u.toString().replace(/%5Bvalue%5D/g, "[value]");
  } catch {
    return "[url]";
  }
}

export interface RedactedUrl {
  /** Origin + path (+ non-secret query keys with masked values); origin only for cross-origin URLs. */
  url: string;
  /** Origin + templated path (ids -> `:id`), no query. */
  pattern: string;
  crossOrigin: boolean;
  origin: string | null;
}

const ID_SEGMENT_RE =
  /^(?:\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{12,}|(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{16,})$/i;

function maskPathSegment(seg: string, count: RedactionCounter): string {
  let decoded = seg;
  try {
    decoded = decodeURIComponent(seg);
  } catch {
    return "[segment]";
  }
  if (/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/.test(decoded)) {
    count("email");
    return "[email]";
  }
  if (/^eyJ/.test(decoded) || (decoded.length >= 24 && /\d/.test(decoded) && /[A-Za-z]/.test(decoded))) {
    count("token");
    return "[token]";
  }
  return seg;
}

/**
 * Redact a request/page URL. Secret query parameters are stripped entirely ("secret query params
 * stripped"), other query values are masked with {@link maskText}; userinfo and fragments are
 * dropped. URLs outside the allowlist are reduced to their origin.
 */
export function redactUrl(raw: string, allowlist: readonly string[], count: RedactionCounter = noop): RedactedUrl {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return { url: "[invalid-url]", pattern: "[invalid-url]", crossOrigin: true, origin: null };
  }
  if (u.protocol === "data:" || u.protocol === "blob:") {
    return { url: `${u.protocol}[inline]`, pattern: `${u.protocol}[inline]`, crossOrigin: false, origin: null };
  }
  if (u.protocol !== "http:" && u.protocol !== "https:" && u.protocol !== "ws:" && u.protocol !== "wss:") {
    return { url: `${u.protocol}[non-http]`, pattern: `${u.protocol}[non-http]`, crossOrigin: true, origin: null };
  }
  if (u.username || u.password) count("url_credentials");
  const httpOrigin = u.origin.replace(/^ws:/, "http:").replace(/^wss:/, "https:");
  const crossOrigin = !allowlist.includes(httpOrigin);
  if (crossOrigin) {
    count("cross_origin_url");
    return { url: u.origin, pattern: u.origin, crossOrigin: true, origin: u.origin };
  }
  const segments = u.pathname.split("/").map((s) => maskPathSegment(s, count));
  const path = segments.join("/");
  const patternPath = u.pathname
    .split("/")
    .map((s) => (s && ID_SEGMENT_RE.test(s) ? ":id" : maskPathSegment(s, noop)))
    .join("/");
  const kept: string[] = [];
  for (const [key, value] of new URLSearchParams(u.search)) {
    if (isSecretParam(key)) {
      count(`query_param:${key.toLowerCase().slice(0, 40)}`);
      continue;
    }
    kept.push(`${encodeURIComponent(key)}=${encodeURIComponent(maskText(value, count))}`);
  }
  if (u.hash) count("url_fragment");
  const query = kept.length ? `?${kept.join("&")}` : "";
  return { url: `${u.origin}${path}${query}`, pattern: `${u.origin}${patternPath}`, crossOrigin: false, origin: u.origin };
}

/** Short tokens that are only sensitive as whole words ("pin", not "shipping"/"spinner"). */
const SENSITIVE_WORD_RE = /\b(pin|cvv|cvc|csc|ssn|otp|tan)\b/;

const SENSITIVE_NAME_RE =
  /(pass(word|wd|code)?|pwd|secret|token|otp|one[-_ ]?time|2fa|mfa|totp|cvv|cvc|csc|card|cc[-_ ]?(num|number|exp)|iban|bic|swift|routing|account[-_ ]?(no|num|number)|ssn|social|tax[-_ ]?id|passport|security[-_ ]?(code|answer)|api[-_ ]?key)/i;

export interface FieldLike {
  tagName: string;
  getAttribute(name: string): string | null;
}

/**
 * True for fields whose input must never be recorded at all (§12.2: passwords, OTP, payment and
 * identity numbers): by input type, autocomplete hint, or name/id/label-like attributes.
 */
export function isSensitiveField(el: FieldLike): boolean {
  const type = (el.getAttribute("type") ?? "").toLowerCase();
  if (type === "password") return true;
  const autocomplete = (el.getAttribute("autocomplete") ?? "").toLowerCase();
  if (/one-time-code|cc-|current-password|new-password/.test(autocomplete)) return true;
  if (el.getAttribute("data-bugclone-mask") !== null || el.getAttribute("data-private") !== null) return true;
  for (const attr of ["name", "id", "aria-label", "placeholder", "data-testid"]) {
    const v = el.getAttribute(attr);
    if (!v) continue;
    const words = v.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_\-.]+/g, " ").toLowerCase();
    if (SENSITIVE_NAME_RE.test(v) || SENSITIVE_WORD_RE.test(words)) return true;
  }
  return false;
}

export function truncate(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, Math.max(0, max - 1))}…`;
}
