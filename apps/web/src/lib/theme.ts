// SPDX-License-Identifier: Apache-2.0
/** Theme preference shared by server (root layout) and client (switcher); no "use client" on purpose. */
export type ThemePreference = "light" | "dark" | "system";
export const THEME_COOKIE = "bc_theme";
export const THEMES: readonly ThemePreference[] = ["system", "light", "dark"];

export function isTheme(value: unknown): value is ThemePreference {
  return value === "light" || value === "dark" || value === "system";
}
