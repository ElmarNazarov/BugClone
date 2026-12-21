// SPDX-License-Identifier: Apache-2.0
/**
 * URL query helpers for shareable list filters (`/projects/{id}/runs?status=FAILED`). Values that
 * are not members of the API enum are dropped, so the UI never forwards arbitrary input upstream.
 */
export type SearchParams = Record<string, string | string[] | undefined>;

export function firstParam(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export function pickEnum<T extends string>(value: string | string[] | undefined, allowed: readonly T[]): T | "" {
  const candidate = firstParam(value);
  return candidate !== undefined && (allowed as readonly string[]).includes(candidate) ? (candidate as T) : "";
}

/** `?a=1&b=2` from the non-empty entries (empty object → ""). */
export function queryString(values: Record<string, string | null | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value) params.set(key, value);
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}
