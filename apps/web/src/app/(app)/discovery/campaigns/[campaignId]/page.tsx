// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { CampaignDetail } from "@/features/discovery/campaign-detail";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("campaign.title");
}

export default async function Page({ params }: { params: Promise<{ campaignId: string }> }) {
  const { campaignId } = await params;
  return <CampaignDetail campaignId={campaignId} />;
}
