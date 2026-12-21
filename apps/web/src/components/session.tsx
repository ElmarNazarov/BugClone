// SPDX-License-Identifier: Apache-2.0
"use client";

import { usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useMemo, type ReactNode } from "react";

import { UNAUTHENTICATED_EVENT } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { type MeOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

interface Session {
  me: MeOut | null;
  loading: boolean;
  error: unknown;
  /** Service principals (agents) may request but never decide approvals. */
  isService: boolean;
}

const SessionContext = createContext<Session>({ me: null, loading: false, error: null, isService: false });

export function loginHref(pathname: string | null): string {
  const next = pathname && pathname !== "/login" ? `?next=${encodeURIComponent(pathname)}` : "";
  return `/login${next}`;
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const { data, loading, error } = useResource("me", (signal) => api.me({ signal }));

  useEffect(() => {
    const onUnauthenticated = () => router.replace(loginHref(pathname));
    window.addEventListener(UNAUTHENTICATED_EVENT, onUnauthenticated);
    return () => window.removeEventListener(UNAUTHENTICATED_EVENT, onUnauthenticated);
  }, [router, pathname]);

  const value = useMemo<Session>(
    () => ({ me: data ?? null, loading, error, isService: data?.kind === "service" }),
    [data, loading, error],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  return useContext(SessionContext);
}
