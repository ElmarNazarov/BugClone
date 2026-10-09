import { type Metadata } from "next";

import { ApprovalsInbox } from "@/features/approvals/approvals-inbox";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("approvals.title");
}

export default function Page() {
  return <ApprovalsInbox />;
}
