// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { CaseList } from "@/features/cases/case-list";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("cases.title");
}

export default function Page() {
  return <CaseList />;
}
