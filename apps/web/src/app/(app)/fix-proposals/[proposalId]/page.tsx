// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { FixProposalDetail } from "@/features/fix-proposals/fix-proposals";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("fix.detailTitle");
}

export default async function Page({ params }: { params: Promise<{ proposalId: string }> }) {
  const { proposalId } = await params;
  return <FixProposalDetail proposalId={proposalId} />;
}
