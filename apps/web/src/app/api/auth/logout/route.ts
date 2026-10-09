import { handleLogout } from "@/server/auth";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export function POST(request: Request): Response {
  return handleLogout(request);
}
