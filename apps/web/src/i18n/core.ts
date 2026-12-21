// SPDX-License-Identifier: Apache-2.0
import { en, type MessageKey, type Messages } from "@/i18n/messages/en";
import { ru } from "@/i18n/messages/ru";

export type Locale = "en" | "ru";
export const LOCALES: readonly Locale[] = ["en", "ru"];
export const DEFAULT_LOCALE: Locale = "en";
export const LOCALE_COOKIE = "bc_locale";

export const catalogs: Record<Locale, Messages> = { en, ru };

export type Vars = Record<string, string | number>;

export function isLocale(value: unknown): value is Locale {
  return typeof value === "string" && (LOCALES as readonly string[]).includes(value);
}

export function interpolate(template: string, vars?: Vars): string {
  if (!vars) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match,
  );
}

export function translate(locale: Locale, key: MessageKey, vars?: Vars): string {
  const catalog = catalogs[locale] ?? en;
  return interpolate(catalog[key] ?? en[key] ?? key, vars);
}

/** Enum label lookup (`<prefix>.<VALUE>`); unknown future enum values fall back to the raw value. */
export function translateEnum(locale: Locale, prefix: string, value: string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const key = `${prefix}.${value}`;
  const catalog = catalogs[locale] as Record<string, string>;
  return catalog[key] ?? (en as Record<string, string>)[key] ?? value;
}

export type { MessageKey, Messages };
