// SPDX-License-Identifier: Apache-2.0
import { type ReactNode } from "react";

import { ProjectFrame } from "@/features/projects/project-context";

export default async function ProjectLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ projectId: string }>;
}) {
  const { projectId } = await params;
  return <ProjectFrame projectId={projectId}>{children}</ProjectFrame>;
}
