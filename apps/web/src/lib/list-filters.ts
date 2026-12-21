// SPDX-License-Identifier: Apache-2.0
/**
 * URL filter parsers of the project lists. Server components (pages) call them on
 * `searchParams`, so this module must stay free of "use client" code: a function exported
 * from a client module is only a reference on the server and cannot be called there.
 */
import {
  APPROVAL_STATUSES,
  APPROVAL_TYPES,
  ARTIFACT_ROLES,
  ARTIFACT_STATUSES,
  DATA_CLASSIFICATIONS,
  RUN_KINDS,
  RUN_STATUSES,
  type ApprovalStatus,
  type ApprovalType,
  type ArtifactRole,
  type ArtifactStatus,
  type DataClassification,
  type RunKind,
  type RunStatus,
} from "@/lib/api/types";
import { firstParam, pickEnum, type SearchParams } from "@/lib/query";

export interface ArtifactFilters {
  role: ArtifactRole | "";
  status: ArtifactStatus | "";
  classification: DataClassification | "";
}

/** Reads `?role=&status=&classification=` (unknown values are ignored, never sent to the API). */
export function artifactFiltersFrom(search: SearchParams): ArtifactFilters {
  return {
    role: pickEnum(search.role, ARTIFACT_ROLES),
    status: pickEnum(search.status, ARTIFACT_STATUSES),
    classification: pickEnum(search.classification, DATA_CLASSIFICATIONS),
  };
}

export interface RunFilters {
  status: RunStatus | "";
  kind: RunKind | "";
}

export function runFiltersFrom(search: SearchParams): RunFilters {
  return { status: pickEnum(search.status, RUN_STATUSES), kind: pickEnum(search.kind, RUN_KINDS) };
}

export type InboxStatus = ApprovalStatus | "all";

export interface InboxFilters {
  status: InboxStatus;
  type: ApprovalType | "";
}

/** `?status=` defaults to PENDING (the inbox); `all` lists every status. */
export function inboxFiltersFrom(search: SearchParams): InboxFilters {
  const raw = firstParam(search.status);
  const status: InboxStatus = raw === "all" ? "all" : pickEnum(raw, APPROVAL_STATUSES) || "PENDING";
  return { status, type: pickEnum(search.type, APPROVAL_TYPES) };
}

/** Tabs of the case page; `?tab=` deep links (hand-offs link to the plan review, the visual lab…). */
export const CASE_TABS = ["overview", "evidence", "analysis", "plan", "runs", "experiments", "fixes", "approvals", "visual"] as const;
export type CaseTab = (typeof CASE_TABS)[number];

export function caseTabFrom(search: SearchParams): CaseTab | "" {
  return pickEnum(search.tab, CASE_TABS);
}

/** `/cases/{id}` or `/cases/{id}?tab=plan`. */
export function caseTabHref(caseId: string, tab?: CaseTab): string {
  return `/cases/${encodeURIComponent(caseId)}${tab && tab !== "overview" ? `?tab=${tab}` : ""}`;
}
