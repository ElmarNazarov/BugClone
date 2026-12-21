// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { RunDetail } from "@/features/runs/run-detail";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("run.title");
}

export default async function Page({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  return <RunDetail runId={runId} />;
}
