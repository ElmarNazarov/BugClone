// SPDX-License-Identifier: Apache-2.0
"use client";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { ShortId } from "@/components/ui";
import { ApprovalReview } from "@/features/approvals/approval-review";
import { useI18n } from "@/i18n/provider";

/** Stand-alone approval review, the target of every APPROVAL_REQUIRED link (§9.4). */
export function ApprovalPage({ approvalId }: { approvalId: string }) {
  const { t } = useI18n();
  return (
    <div className="space-y-4">
      <Breadcrumbs project={undefined} items={[{ label: t("approval.title") }]} />
      <h1 className="text-xl font-semibold tracking-tight">
        {t("approval.title")} <ShortId value={approvalId} />
      </h1>
      <ApprovalReview approvalId={approvalId} />
    </div>
  );
}
