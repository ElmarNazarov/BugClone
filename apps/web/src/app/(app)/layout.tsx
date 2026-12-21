// SPDX-License-Identifier: Apache-2.0
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { type ReactNode } from "react";

import { AppShell } from "@/components/app-shell";
import { SESSION_COOKIE } from "@/server/session";

/** Authenticated area. `src/proxy.ts` redirects with `?next=`; this is the server-side backstop. */
export default async function AuthenticatedLayout({ children }: { children: ReactNode }) {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) redirect("/login");
  return <AppShell>{children}</AppShell>;
}
