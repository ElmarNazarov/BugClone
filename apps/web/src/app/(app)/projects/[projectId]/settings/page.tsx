// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ProjectSettings } from "@/features/settings/project-settings";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("settings.title");
}

export default function Page() {
  return <ProjectSettings />;
}
