// SPDX-License-Identifier: Apache-2.0
import { type Metadata } from "next";

import { ExperimentDetail } from "@/features/experiments/experiments";
import { pageMetadata } from "@/server/locale";

export function generateMetadata(): Promise<Metadata> {
  return pageMetadata("experiments.detailTitle");
}

export default async function Page({ params }: { params: Promise<{ experimentId: string }> }) {
  const { experimentId } = await params;
  return <ExperimentDetail experimentId={experimentId} />;
}
