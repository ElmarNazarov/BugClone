// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { type ComponentProps } from "react";

/** Single import point for in-app links (mocked as a plain anchor in unit tests). */
export function AppLink(props: ComponentProps<typeof Link>) {
  return <Link {...props} />;
}
