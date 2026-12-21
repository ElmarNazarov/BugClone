// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { WorkersView } from "@/features/admin/workers-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("workers.title");
}

export default function Page() {
  return <WorkersView />;
}
