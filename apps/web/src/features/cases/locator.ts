// SPDX-License-Identifier: Apache-2.0
import { type I18n } from "@/i18n/provider";
import { type Locator } from "@/lib/api/types";

/** Renders an evidence locator (page / time range / frame / event / line / bbox / jsonpath) – FR-08. */
export function describeLocator(locator: Locator, t: I18n["t"]): string {
  const parts: string[] = [];
  if (locator.page !== null && locator.page !== undefined) parts.push(t("locator.page", { page: locator.page }));
  if (locator.start_ms !== null && locator.start_ms !== undefined)
    parts.push(t("locator.timestamp", { start: locator.start_ms, end: locator.end_ms ?? locator.start_ms }));
  if (locator.frame_index !== null && locator.frame_index !== undefined) parts.push(t("locator.frame", { frame: locator.frame_index }));
  if (locator.event_id) parts.push(t("locator.event", { event: locator.event_id }));
  if (locator.line !== null && locator.line !== undefined) parts.push(t("locator.line", { line: locator.line }));
  if (locator.bbox) parts.push(t("locator.bbox", { bbox: locator.bbox.join(", ") }));
  if (locator.jsonpath) parts.push(t("locator.jsonpath", { path: locator.jsonpath }));
  if (parts.length === 0) parts.push(t("locator.whole"));
  return parts.join(" · ");
}
