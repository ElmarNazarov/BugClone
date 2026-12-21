// SPDX-License-Identifier: Apache-2.0
"use client";

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import { THEME_COOKIE, type ThemePreference } from "@/lib/theme";

interface ThemeContextValue {
  theme: ThemePreference;
  setTheme: (theme: ThemePreference) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

/**
 * Light/dark/system theme. The server renders `data-theme` from the cookie (no flash);
 * "system" leaves the attribute off so `prefers-color-scheme` decides in CSS.
 */
export function ThemeProvider({ initialTheme, children }: { initialTheme: ThemePreference; children: ReactNode }) {
  const [theme, setThemeState] = useState<ThemePreference>(initialTheme);
  const setTheme = useCallback((next: ThemePreference) => {
    setThemeState(next);
    document.cookie = `${THEME_COOKIE}=${next}; Path=/; Max-Age=31536000; SameSite=Lax`;
    if (next === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = next;
  }, []);
  const value = useMemo(() => ({ theme, setTheme }), [theme, setTheme]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error("useTheme must be used inside <ThemeProvider>");
  return ctx;
}
