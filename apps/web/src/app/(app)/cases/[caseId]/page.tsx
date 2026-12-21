// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { CaseDetail } from "@/features/cases/case-detail";
import { caseTabFrom } from "@/lib/list-filters";
import { type SearchParams } from "@/lib/query";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("case.title");
}

export default async function Page({ params, searchParams }: { params: Promise<{ caseId: string }>; searchParams: Promise<SearchParams> }) {
  const { caseId } = await params;
  return <CaseDetail caseId={caseId} initialTab={caseTabFrom(await searchParams) || undefined} />;
}
