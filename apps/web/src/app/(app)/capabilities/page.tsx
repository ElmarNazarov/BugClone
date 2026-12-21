// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { CapabilitiesView } from "@/features/admin/capabilities-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("capabilities.title");
}

export default function Page() {
  return <CapabilitiesView />;
}
