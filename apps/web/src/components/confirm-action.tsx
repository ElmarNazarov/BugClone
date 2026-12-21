// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Button, Notice } from "@/components/ui";
import { useI18n } from "@/i18n/provider";

/**
 * A destructive or irreversible action behind an inline confirmation (keyboard-first, NFR-27):
 * focus moves to the safe choice when the confirmation opens, Escape closes it, focus returns to
 * the trigger, and the outcome is announced through a live region.
 */
export function ConfirmAction({
  label,
  confirmText,
  confirmLabel,
  doneText,
  onConfirm,
  disabled = false,
  variant = "danger",
}: {
  label: string;
  confirmText: string;
  confirmLabel: string;
  doneText?: string;
  onConfirm: () => Promise<unknown>;
  disabled?: boolean;
  variant?: "danger" | "secondary";
}) {
  const { t } = useI18n();
  const textId = useId();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  const backRef = useRef<HTMLButtonElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);

  useEffect(() => {
    if (confirming) backRef.current?.focus();
    else if (opened.current) triggerRef.current?.focus();
    opened.current = confirming;
  }, [confirming]);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      setDone(true);
      setConfirming(false);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Escape" && !busy) {
      event.stopPropagation();
      setConfirming(false);
    }
  };

  return (
    <div className="space-y-2">
      {!confirming ? (
        <Button ref={triggerRef} variant={variant} onClick={() => setConfirming(true)} disabled={disabled || done}>
          {label}
        </Button>
      ) : (
        <div role="alertdialog" aria-labelledby={textId} className="space-y-2 rounded-md border border-danger-line bg-danger-bg p-3">
          <p id={textId} className="text-sm text-danger-fg">
            {confirmText}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button variant="danger" onClick={run} onKeyDown={onKeyDown} busy={busy} disabled={busy}>
              {confirmLabel}
            </Button>
            <Button ref={backRef} onClick={() => setConfirming(false)} onKeyDown={onKeyDown} disabled={busy}>
              {t("common.back")}
            </Button>
          </div>
        </div>
      )}
      {done && doneText ? (
        <Notice tone="info" live>
          {doneText}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}
