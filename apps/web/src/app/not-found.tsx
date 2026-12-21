// SPDX-License-Identifier: Apache-2.0
"use client";

import { AppLink } from "@/components/link";
import { useI18n } from "@/i18n/provider";

export default function NotFound() {
  const { t } = useI18n();
  return (
    <main id="main" className="mx-auto max-w-xl px-4 py-16 text-center">
      <h1 className="text-xl font-semibold">{t("notFound.title")}</h1>
      <p className="mt-2 text-muted">{t("notFound.body")}</p>
      <p className="mt-6">
        <AppLink href="/projects">{t("notFound.home")}</AppLink>
      </p>
    </main>
  );
}
