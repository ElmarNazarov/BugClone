// SPDX-License-Identifier: Apache-2.0
/**
 * Client-side affordances only (§10.1: "client hides buttons based on permissions, server enforces
 * independently"). Unknown roles never hide anything — the API stays the authority.
 */
import type { Role } from "@/lib/api/types";

export type UiAction =
  | "case:write"
  | "run:write"
  | "artifact:write"
  | "source:write"
  | "export:request"
  | "approval:decide"
  | "audit:read"
  | "project:admin"
  | "discovery:write"
  | "integration:request";

const ROLE_ACTIONS: Record<Role, ReadonlySet<UiAction>> = {
  owner: new Set<UiAction>([
    "case:write",
    "run:write",
    "artifact:write",
    "source:write",
    "export:request",
    "approval:decide",
    "audit:read",
    "project:admin",
    "discovery:write",
    "integration:request",
  ]),
  developer: new Set<UiAction>([
    "case:write",
    "run:write",
    "artifact:write",
    "source:write",
    "export:request",
    "approval:decide",
    "discovery:write",
    "integration:request",
  ]),
  reviewer: new Set<UiAction>(["approval:decide", "audit:read"]),
  operator: new Set<UiAction>([]),
  agent: new Set<UiAction>(["case:write", "run:write", "artifact:write"]),
};

export function can(role: Role | null | undefined, action: UiAction): boolean {
  if (!role) return true;
  return ROLE_ACTIONS[role]?.has(action) ?? true;
}
