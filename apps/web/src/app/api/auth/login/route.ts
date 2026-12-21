// SPDX-License-Identifier: Apache-2.0
import { handleLogin } from "@/server/auth";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export async function POST(request: Request): Promise<Response> {
  return handleLogin(request);
}
