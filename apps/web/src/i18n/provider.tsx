// SPDX-License-Identifier: Apache-2.0
"use client";

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import {
  LOCALE_COOKIE,
  translate,
  translateEnum,
  type Locale,
  type MessageKey,
  type Vars,
} from "@/i18n/core";

export interface I18n {
  locale: Locale;
  setLocale: (locale: Locale) => void;
  t: (key: MessageKey, vars?: Vars) => string;
  /** Label for an enum value: `tEnum("verdict", "FLAKY")`. */
  tEnum: (prefix: string, value: string | null | undefined) => string;
  formatDateTime: (iso: string | null | undefined) => string;
  formatNumber: (value: number | null | undefined, options?: Intl.NumberFormatOptions) => string;
  formatBytes: (value: number | null | undefined) => string;
  /** "in 12 minutes" / "3 hours ago" relative to `now` (ms). */
  formatRelative: (iso: string | null | undefined, now?: number) => string;
  /** Milliseconds as "1.2 s" / "350 ms". */
  formatDuration: (ms: number | null | undefined) => string;
}

const I18nContext = createContext<I18n | null>(null);

const INTL_LOCALE: Record<Locale, string> = { en: "en-US", ru: "ru-RU" };
const BYTE_UNITS = ["B", "KiB", "MiB", "GiB", "TiB"];
const RELATIVE_STEPS: Array<[Intl.RelativeTimeFormatUnit, number]> = [
  ["second", 60],
  ["minute", 60],
  ["hour", 24],
  ["day", 30],
  ["month", 12],
  ["year", Number.POSITIVE_INFINITY],
];

export function I18nProvider({ initialLocale, children }: { initialLocale: Locale; children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(initialLocale);

  const setLocale = useCallback((next: Locale) => {
    setLocaleState(next);
    document.cookie = `${LOCALE_COOKIE}=${next}; Path=/; Max-Age=31536000; SameSite=Lax`;
    document.documentElement.lang = next;
  }, []);

  const value = useMemo<I18n>(() => {
    const intl = INTL_LOCALE[locale];
    const dateFormat = new Intl.DateTimeFormat(intl, { dateStyle: "medium", timeStyle: "short" });
    const relative = new Intl.RelativeTimeFormat(intl, { numeric: "auto" });
    return {
      locale,
      setLocale,
      t: (key, vars) => translate(locale, key, vars),
      tEnum: (prefix, v) => translateEnum(locale, prefix, v),
      formatDateTime: (iso) => {
        if (!iso) return "—";
        const date = new Date(iso);
        return Number.isNaN(date.getTime()) ? iso : dateFormat.format(date);
      },
      formatNumber: (n, options) =>
        n === null || n === undefined || Number.isNaN(n) ? "—" : new Intl.NumberFormat(intl, options).format(n),
      formatBytes: (n) => {
        if (n === null || n === undefined || Number.isNaN(n)) return "—";
        let size = n;
        let unit = 0;
        while (size >= 1024 && unit < BYTE_UNITS.length - 1) {
          size /= 1024;
          unit += 1;
        }
        const digits = unit === 0 ? 0 : 1;
        return `${new Intl.NumberFormat(intl, { maximumFractionDigits: digits }).format(size)} ${BYTE_UNITS[unit]}`;
      },
      formatRelative: (iso, now = Date.now()) => {
        if (!iso) return "—";
        const time = new Date(iso).getTime();
        if (Number.isNaN(time)) return iso;
        let amount = (time - now) / 1000;
        for (const [unit, size] of RELATIVE_STEPS) {
          if (Math.abs(amount) < size) return relative.format(Math.round(amount), unit);
          amount /= size;
        }
        return relative.format(Math.round(amount), "year");
      },
      formatDuration: (ms) => {
        if (ms === null || ms === undefined || Number.isNaN(ms)) return "—";
        if (Math.abs(ms) < 1000) return `${new Intl.NumberFormat(intl, { maximumFractionDigits: 0 }).format(ms)} ms`;
        return `${new Intl.NumberFormat(intl, { maximumFractionDigits: 1 }).format(ms / 1000)} s`;
      },
    };
  }, [locale, setLocale]);

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  const ctx = useContext(I18nContext);
  if (!ctx) throw new Error("useI18n must be used inside <I18nProvider>");
  return ctx;
}
