// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ArtifactsView } from "@/features/artifacts/artifacts-view";
import { artifactFiltersFrom } from "@/lib/list-filters";
import { type SearchParams } from "@/lib/query";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("artifacts.title");
}

export default async function Page({ searchParams }: { searchParams: Promise<SearchParams> }) {
  return <ArtifactsView initialFilters={artifactFiltersFrom(await searchParams)} />;
}
