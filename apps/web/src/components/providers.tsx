// SPDX-License-Identifier: Apache-2.0
"use client";

import { type ReactNode } from "react";

import { ThemeProvider } from "@/components/theme";
import { type ThemePreference } from "@/lib/theme";
import { type Locale } from "@/i18n/core";
import { I18nProvider } from "@/i18n/provider";

export function Providers({
  locale,
  theme,
  children,
}: {
  locale: Locale;
  theme: ThemePreference;
  children: ReactNode;
}) {
  return (
    <I18nProvider initialLocale={locale}>
      <ThemeProvider initialTheme={theme}>{children}</ThemeProvider>
    </I18nProvider>
  );
}
