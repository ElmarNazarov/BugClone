// SPDX-License-Identifier: Apache-2.0
import { startUpstream } from "./upstream";

/** Starts the synthetic upstream on the port the runner gave the web server (BUGCLONE_API_URL). */
export default async function globalSetup(): Promise<() => Promise<void>> {
  const port = Number(process.env.E2E_UPSTREAM_PORT);
  if (!Number.isInteger(port) || port <= 0) {
    throw new Error("E2E_UPSTREAM_PORT is not set. Run `pnpm --filter @bugclone/web test:e2e` (scripts/e2e.mjs).");
  }
  const upstream = await startUpstream(port);
  return async () => {
    await upstream.close();
    if (upstream.unexpected.length > 0) {
      throw new Error(`requests reached the upstream API that the e2e mock does not serve: ${upstream.unexpected.join(", ")}`);
    }
  };
}
