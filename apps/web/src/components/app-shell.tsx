// SPDX-License-Identifier: Apache-2.0
"use client";

import { usePathname, useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";

import { AppLink } from "@/components/link";
import { SessionProvider, useSession } from "@/components/session";
import { useTheme } from "@/components/theme";
import { THEMES, type ThemePreference } from "@/lib/theme";
import { Button, cx } from "@/components/ui";
import { LOCALES, isLocale } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";

const NAV = [
  { href: "/projects", key: "nav.projects" },
  { href: "/tokens", key: "nav.tokens" },
  { href: "/admin/workers", key: "nav.workers" },
  { href: "/capabilities", key: "nav.capabilities" },
] as const;

export function isActivePath(pathname: string | null, href: string): boolean {
  if (!pathname) return false;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function PreferenceControls() {
  const { t, locale, setLocale } = useI18n();
  const { theme, setTheme } = useTheme();
  return (
    <div className="flex items-center gap-2">
      <label className="sr-only" htmlFor="bc-locale">
        {t("nav.language")}
      </label>
      <select
        id="bc-locale"
        value={locale}
        onChange={(event) => {
          if (isLocale(event.target.value)) setLocale(event.target.value);
        }}
        className="rounded-md border border-control bg-surface px-1.5 py-1 text-xs"
      >
        {LOCALES.map((value) => (
          <option key={value} value={value}>
            {t(`locale.${value}`)}
          </option>
        ))}
      </select>
      <label className="sr-only" htmlFor="bc-theme">
        {t("nav.theme")}
      </label>
      <select
        id="bc-theme"
        value={theme}
        onChange={(event) => setTheme(event.target.value as ThemePreference)}
        className="rounded-md border border-control bg-surface px-1.5 py-1 text-xs"
      >
        {THEMES.map((value) => (
          <option key={value} value={value}>
            {t(`theme.${value}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

function UserMenu() {
  const { t } = useI18n();
  const { me } = useSession();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  return (
    <div className="flex items-center gap-2">
      {me ? (
        <span className="hidden text-xs text-muted sm:inline" title={me.subject}>
          {t("nav.signedInAs", { name: me.display_name || me.subject })}
          {me.kind === "service" ? ` (${t("nav.serviceAccount")})` : ""}
        </span>
      ) : null}
      <Button
        variant="ghost"
        className="px-2 py-1 text-xs"
        busy={busy}
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
          } finally {
            router.replace("/login");
          }
        }}
      >
        {t("nav.signOut")}
      </Button>
    </div>
  );
}

function Shell({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const pathname = usePathname();
  return (
    <div className="flex min-h-screen flex-col">
      <a
        href="#main"
        className="sr-only z-50 rounded bg-accent px-3 py-2 text-accent-fg focus:not-sr-only focus:fixed focus:left-2 focus:top-2"
      >
        {t("nav.skipToContent")}
      </a>
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-2">
          <AppLink href="/projects" className="flex items-center gap-2 font-semibold text-fg no-underline">
            <span aria-hidden="true" className="inline-block h-5 w-5 rounded bg-accent" />
            {t("app.name")}
          </AppLink>
          <nav aria-label={t("nav.main")} className="order-3 w-full overflow-x-auto sm:order-none sm:w-auto">
            <ul className="flex gap-1">
              {NAV.map((item) => {
                const active = isActivePath(pathname, item.href);
                return (
                  <li key={item.href}>
                    <AppLink
                      href={item.href}
                      aria-current={active ? "page" : undefined}
                      className={cx(
                        "block whitespace-nowrap rounded-md px-2.5 py-1.5 text-sm no-underline",
                        active ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg",
                      )}
                    >
                      {t(item.key)}
                    </AppLink>
                  </li>
                );
              })}
            </ul>
          </nav>
          <div className="ml-auto flex items-center gap-3">
            <PreferenceControls />
            <UserMenu />
          </div>
        </div>
      </header>
      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 focus:outline-none">
        {children}
      </main>
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <SessionProvider>
      <Shell>{children}</Shell>
    </SessionProvider>
  );
}
