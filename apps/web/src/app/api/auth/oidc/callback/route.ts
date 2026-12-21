// SPDX-License-Identifier: Apache-2.0
import { handleOidcCallback } from "@/server/oidc";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export async function GET(request: Request): Promise<Response> {
  return handleOidcCallback(request);
}
