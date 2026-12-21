// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { FindingDetail } from "@/features/discovery/campaign-detail";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("finding.title");
}

export default async function Page({ params }: { params: Promise<{ findingId: string }> }) {
  const { findingId } = await params;
  return <FindingDetail findingId={findingId} />;
}
