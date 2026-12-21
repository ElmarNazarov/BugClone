// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ProjectRuns } from "@/features/runs/project-runs";
import { runFiltersFrom } from "@/lib/list-filters";
import { type SearchParams } from "@/lib/query";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("runs.projectTitle");
}

export default async function Page({ searchParams }: { searchParams: Promise<SearchParams> }) {
  return <ProjectRuns initialFilters={runFiltersFrom(await searchParams)} />;
}
