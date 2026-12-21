// SPDX-License-Identifier: Apache-2.0
import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "@/server/session";

/**
 * Next.js 16 request proxy (formerly "middleware"): unauthenticated page requests are sent to the
 * sign-in page with a `next` parameter. The API proxy and auth routes answer 401 themselves.
 */
export function proxy(request: NextRequest): NextResponse {
  if (request.cookies.get(SESSION_COOKIE)?.value) return NextResponse.next();
  const target = request.nextUrl.clone();
  const next = `${request.nextUrl.pathname}${request.nextUrl.search}`;
  target.pathname = "/login";
  target.search = next === "/" ? "" : `?next=${encodeURIComponent(next)}`;
  return NextResponse.redirect(target);
}

export const config = {
  matcher: ["/((?!api/|_next/|login|favicon\\.ico|robots\\.txt).*)"],
};
