// SPDX-License-Identifier: Apache-2.0
import { type Metadata, type Viewport } from "next";
import { cookies } from "next/headers";
import { type ReactNode } from "react";

import { Providers } from "@/components/providers";
import { THEME_COOKIE, isTheme, type ThemePreference } from "@/lib/theme";
import { requestLocale } from "@/server/locale";

import "./globals.css";

export const metadata: Metadata = {
  title: { default: "BugClone", template: "%s · BugClone" },
  description: "Reproduce bugs as verified, minimal, synthetic-data bug capsules.",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  const cookieStore = await cookies();
  const locale = await requestLocale();
  const themeCookie = cookieStore.get(THEME_COOKIE)?.value;
  const theme: ThemePreference = isTheme(themeCookie) ? themeCookie : "system";
  return (
    <html lang={locale} data-theme={theme === "system" ? undefined : theme} suppressHydrationWarning>
      <body className="bg-bg text-fg antialiased">
        <Providers locale={locale} theme={theme}>
          {children}
        </Providers>
      </body>
    </html>
  );
}
