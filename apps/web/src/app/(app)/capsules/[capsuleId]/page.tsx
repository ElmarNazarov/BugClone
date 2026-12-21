// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { CapsuleView } from "@/features/capsules/capsule-view";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("capsule.title");
}

export default async function Page({ params }: { params: Promise<{ capsuleId: string }> }) {
  const { capsuleId } = await params;
  return <CapsuleView capsuleId={capsuleId} />;
}
