// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { IntegrationsView } from "@/features/integrations/integrations-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("integrations.title");
}

export default function Page() {
  return <IntegrationsView />;
}
