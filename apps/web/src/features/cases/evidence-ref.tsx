// SPDX-License-Identifier: Apache-2.0
"use client";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { ShortId } from "@/components/ui";
import { describeLocator } from "@/features/cases/locator";
import { useI18n } from "@/i18n/provider";
import { type Locator } from "@/lib/api/types";

/**
 * The exact evidence behind a claim (FR-08): artifact, locator (page, time, frame, bbox, line…) and a
 * short-lived download. Without an artifact the claim is shown as unconfirmed, never as evidence.
 */
export function EvidenceRef({ artifactId, locator, download = true }: { artifactId: string | null | undefined; locator?: Locator | null; download?: boolean }) {
  const { t } = useI18n();
  const id = artifactId ?? locator?.artifact_id ?? null;
  if (!id) return <span className="text-xs text-warn-fg">{t("analysis.unconfirmedNoLocator")}</span>;
  return (
    <div className="space-y-1 text-xs">
      <span className="block">
        <ShortId value={id} />
        {locator ? <> · {describeLocator(locator, t)}</> : null}
      </span>
      {download ? (
        <ArtifactDownloadButton artifactId={id} label={t("lab.downloadEvidence")} ariaLabel={t("evidence.downloadNamed", { label: t("lab.downloadEvidence"), id })} compact variant="ghost" />
      ) : null}
    </div>
  );
}
