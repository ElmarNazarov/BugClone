// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { SourcesView } from "@/features/sources/sources-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("sources.title");
}

export default function Page() {
  return <SourcesView />;
}
