import { type Metadata } from "next";

import { ArtifactsView, artifactFiltersFrom } from "@/features/artifacts/artifacts-view";
import { type SearchParams } from "@/lib/query";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("artifacts.title");
}

export default async function Page({ searchParams }: { searchParams: Promise<SearchParams> }) {
  return <ArtifactsView initialFilters={artifactFiltersFrom(await searchParams)} />;
}
