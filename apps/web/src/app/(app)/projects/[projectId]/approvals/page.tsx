// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ApprovalsInbox } from "@/features/approvals/approvals-inbox";
import { inboxFiltersFrom } from "@/lib/list-filters";
import { type SearchParams } from "@/lib/query";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("approvals.title");
}

export default async function Page({ searchParams }: { searchParams: Promise<SearchParams> }) {
  return <ApprovalsInbox initialFilters={inboxFiltersFrom(await searchParams)} />;
}
