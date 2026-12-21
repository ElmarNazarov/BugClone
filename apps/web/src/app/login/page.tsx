// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { LoginForm } from "@/features/auth/login-form";
import { getConfig } from "@/server/config";
import { safeNextPath } from "@/server/http";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("login.title");
}
export const dynamic = "force-dynamic";

function oidcEnabled(): boolean {
  try {
    return getConfig().oidc !== null;
  } catch {
    return false;
  }
}

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const next = safeNextPath(typeof params.next === "string" ? params.next : null);
  const error = typeof params.error === "string" ? params.error : null;
  return <LoginForm next={next} oidcEnabled={oidcEnabled()} errorCode={error} />;
}
