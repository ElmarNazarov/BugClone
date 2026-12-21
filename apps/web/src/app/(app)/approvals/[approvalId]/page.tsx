// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ApprovalPage } from "@/features/approvals/approval-page";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("approval.title");
}

export default async function Page({ params }: { params: Promise<{ approvalId: string }> }) {
  const { approvalId } = await params;
  return <ApprovalPage approvalId={approvalId} />;
}
