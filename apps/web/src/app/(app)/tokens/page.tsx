// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { TokensView } from "@/features/admin/tokens-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("tokens.title");
}

export default function Page() {
  return <TokensView />;
}
