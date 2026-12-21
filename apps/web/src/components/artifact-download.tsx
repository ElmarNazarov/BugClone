// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";

import { ErrorView } from "@/components/error-view";
import { Button, Notice } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { artifactLink, triggerDownload } from "@/lib/api/download";

/**
 * Downloads one artifact through a short-lived signed link (≤ 5 min, NFR-25). Errors such as
 * APPROVAL_REQUIRED or a missing restricted-read scope are shown inline with the review link.
 */
export function ArtifactDownloadButton({
  artifactId,
  fileName,
  label,
  variant = "secondary",
  compact = false,
  ariaLabel,
}: {
  artifactId: string;
  fileName?: string;
  label?: string;
  /** Distinct accessible name when several buttons share a visible label (it must start with it). */
  ariaLabel?: string;
  variant?: "primary" | "secondary" | "ghost";
  compact?: boolean;
}) {
  const { t, formatDateTime } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [status, setStatus] = useState<string | null>(null);
  const download = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const link = await artifactLink(artifactId);
      triggerDownload(link.href, fileName);
      setStatus(t("download.started", { time: formatDateTime(link.expiresAt) }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-1.5">
      <Button
        variant={variant}
        className={compact ? "px-2 py-0.5 text-xs" : undefined}
        onClick={download}
        busy={busy}
        disabled={busy}
        aria-label={ariaLabel}
      >
        {label ?? t("common.download")}
      </Button>
      {status ? (
        <Notice tone="info" live>
          {status}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}
