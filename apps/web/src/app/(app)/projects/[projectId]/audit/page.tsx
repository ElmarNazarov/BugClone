// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { AuditLog } from "@/features/audit/audit-log";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("audit.title");
}

export default function Page() {
  return <AuditLog />;
}
