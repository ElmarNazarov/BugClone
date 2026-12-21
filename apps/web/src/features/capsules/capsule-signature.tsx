// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useState } from "react";

import { ErrorView, isNotFound } from "@/components/error-view";
import { Button, CopyButton, KeyValues, Loading, Mono, Notice, ShortId } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type CapsuleSignature, type SigningKeyOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

/** File name the verification hint tells the reviewer to save the public key under. */
export const SIGNING_KEY_FILE = "bugclone-capsule-key.pem";

/** `key_id` must be `sha256:` + the fingerprint of the raw public key (contracts 0.11, §7). */
export function signingKeyConsistent(key: SigningKeyOut): boolean {
  return /^[0-9a-f]{64}$/.test(key.fingerprint_sha256) && key.key_id === `sha256:${key.fingerprint_sha256}`;
}

export type SignatureMatch = "unsigned" | "deployment_key" | "other_key" | "unknown";

/**
 * Compares the key id a capsule was signed with against the deployment's signing key. This is a key
 * identity check only: the browser does not verify the Ed25519 signature (canonical manifest JSON is
 * recomputed by `bugclone capsule verify`, which the hint below runs offline).
 */
export function signatureMatch(signature: CapsuleSignature | null | undefined, key: SigningKeyOut | null | undefined): SignatureMatch {
  if (!signature) return "unsigned";
  if (!key || !signingKeyConsistent(key)) return "unknown";
  return signature.key_id === key.key_id ? "deployment_key" : "other_key";
}

/** Offline verification command: file hashes, manifest hash and the signature against the saved key. */
export function verifyCommand(fileName: string, manifestHash: string | null | undefined, signed: boolean): string {
  const parts = ["bugclone", "capsule", "verify", `./${fileName}`];
  if (signed) parts.push("--public-key", SIGNING_KEY_FILE, "--require-signature");
  if (manifestHash) parts.push("--manifest-hash", manifestHash);
  return parts.join(" ");
}

/** Saves the PEM through a same-document blob: URL (no network request, revoked right after). */
function SaveKeyButton({ pem }: { pem: string }) {
  const { t } = useI18n();
  const [saved, setSaved] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  useEffect(
    () => () => {
      if (url) URL.revokeObjectURL(url);
    },
    [url],
  );
  if (typeof URL.createObjectURL !== "function") return null;
  return (
    <Button
      variant="ghost"
      className="px-1.5 py-0.5 text-xs"
      onClick={() => {
        const next = URL.createObjectURL(new Blob([pem], { type: "application/x-pem-file" }));
        const anchor = document.createElement("a");
        anchor.href = next;
        anchor.download = SIGNING_KEY_FILE;
        anchor.rel = "noopener";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setUrl(next);
        setSaved(true);
      }}
    >
      {saved ? t("signing.saved") : t("signing.save", { file: SIGNING_KEY_FILE })}
    </Button>
  );
}

/**
 * Capsule signature panel (FR-36, FP-28): the key the capsule was signed with, the deployment's
 * public signing key (`GET /capsules/signing-key`), whether they match, and the exact offline
 * command that verifies integrity and signature. Never claims a verification it did not perform.
 */
export function CapsuleSignaturePanel({
  signature,
  manifestHash,
  fileName,
}: {
  signature: CapsuleSignature | null | undefined;
  manifestHash: string | null | undefined;
  fileName: string;
}) {
  const { t } = useI18n();
  const keyHeading = useId();
  const verifyHeading = useId();
  const key = useResource("capsule-signing-key", (signal) => api.getSigningKey({ signal }));
  const match = signatureMatch(signature, key.data);
  const command = verifyCommand(fileName, manifestHash, !!signature);
  return (
    <div className="space-y-3">
      {match === "unsigned" ? <Notice tone="warn">{t("signing.unsigned")}</Notice> : null}
      {signature ? (
        <KeyValues
          items={[
            [t("signing.algorithm"), <Mono key="a">{signature.algorithm ?? "ed25519"}</Mono>],
            [t("signing.signedWith"), <ShortId key="k" value={signature.key_id} length={23} />],
          ]}
        />
      ) : null}
      {match === "deployment_key" ? <Notice tone="info">{t("signing.matchesDeployment")}</Notice> : null}
      {match === "other_key" ? <Notice tone="warn">{t("signing.otherKey")}</Notice> : null}

      <section className="space-y-2" aria-labelledby={keyHeading}>
        <h3 id={keyHeading} className="text-sm font-semibold">
          {t("signing.deploymentKey")}
        </h3>
        {key.loading && !key.data ? <Loading /> : null}
        {key.error ? isNotFound(key.error) ? <Notice tone="neutral">{t("signing.unavailable")}</Notice> : <ErrorView error={key.error} onRetry={key.reload} /> : null}
        {key.data ? (
          <>
            {!signingKeyConsistent(key.data) ? <Notice tone="danger">{t("signing.inconsistent")}</Notice> : null}
            <KeyValues
              items={[
                [t("signing.keyId"), <Mono key="id" className="break-all text-xs">{key.data.key_id}</Mono>],
                [t("signing.fingerprint"), <Mono key="fp" className="break-all text-xs">{key.data.fingerprint_sha256}</Mono>],
                [t("signing.algorithm"), <Mono key="alg">{key.data.algorithm ?? "ed25519"}</Mono>],
              ]}
            />
            <div className="flex flex-wrap items-center gap-2">
              <CopyButton value={key.data.public_key_pem} label={t("signing.publicKey")} />
              <SaveKeyButton pem={key.data.public_key_pem} />
            </div>
            <details className="text-sm">
              <summary className="cursor-pointer select-none text-accent-text">{t("signing.showPem")}</summary>
              <pre className="mt-2 whitespace-pre-wrap break-all rounded-md border border-line bg-surface-2 p-2 font-mono text-xs">{key.data.public_key_pem}</pre>
            </details>
          </>
        ) : null}
      </section>

      <section className="space-y-2" aria-labelledby={verifyHeading}>
        <h3 id={verifyHeading} className="text-sm font-semibold">
          {t("signing.verifyTitle")}
        </h3>
        <p className="text-xs text-muted">{signature ? t("signing.verifyHelp", { file: SIGNING_KEY_FILE }) : t("signing.verifyHelpUnsigned")}</p>
        <div className="flex items-start gap-2">
          <code className="min-w-0 flex-1 break-all rounded bg-surface-2 px-2 py-1 text-xs">{command}</code>
          <CopyButton value={command} label={t("signing.verifyTitle")} />
        </div>
      </section>
    </div>
  );
}
