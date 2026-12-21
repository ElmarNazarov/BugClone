// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ProjectsList } from "@/features/projects/projects-list";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("projects.title");
}

export default function Page() {
  return <ProjectsList />;
}
