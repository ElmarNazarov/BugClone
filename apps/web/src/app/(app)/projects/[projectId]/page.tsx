// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ProjectOverview } from "@/features/projects/project-overview";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("projectNav.overview");
}

export default function Page() {
  return <ProjectOverview />;
}
