// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { CaseWizard } from "@/features/cases/case-wizard";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("wizard.title");
}

export default function Page() {
  return <CaseWizard />;
}
