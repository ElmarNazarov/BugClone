import { type Metadata } from "next";

import { ArtifactsView } from "@/features/artifacts/artifacts-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("artifacts.title");
}

export default function Page() {
  return <ArtifactsView />;
}
