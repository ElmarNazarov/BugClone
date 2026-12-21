// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";
import { cookies, headers } from "next/headers";

import { DEFAULT_LOCALE, LOCALE_COOKIE, isLocale, translate, type Locale, type MessageKey } from "@/i18n/core";

/** Cookie choice wins; otherwise the first Accept-Language entry (ru* → Russian), else English. */
export function preferredLocale(cookieValue: string | undefined, acceptLanguage: string | null): Locale {
  if (isLocale(cookieValue)) return cookieValue;
  const primary = acceptLanguage?.split(",")[0]?.trim().toLowerCase() ?? "";
  return primary.startsWith("ru") ? "ru" : DEFAULT_LOCALE;
}

export async function requestLocale(): Promise<Locale> {
  const cookieStore = await cookies();
  const headerStore = await headers();
  return preferredLocale(cookieStore.get(LOCALE_COOKIE)?.value, headerStore.get("accept-language"));
}

/** Localized document title for a page (`generateMetadata`). */
export async function pageMetadata(key: MessageKey): Promise<Metadata> {
  return { title: translate(await requestLocale(), key) };
}
