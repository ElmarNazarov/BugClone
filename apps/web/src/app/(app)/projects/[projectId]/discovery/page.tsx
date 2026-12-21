// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { DiscoveryView } from "@/features/discovery/discovery-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("discovery.title");
}

export default function Page() {
  return <DiscoveryView />;
}
