# SPDX-License-Identifier: Apache-2.0
"""Container health probes for the BugClone images (Docker HEALTHCHECK, compose ``--wait``).

Usage inside an image: ``python /usr/local/lib/bugclone/healthcheck.py api|worker|mcp``.

* ``api``: ``GET /healthz`` on the API port answers 200 (liveness; readiness is ``/readyz``).
* ``worker``: the executor's Prometheus registry answers on ``BUGCLONE_ORCHESTRATOR_METRICS_PORT``
  and exposes the worker metrics (``bugclone_queue_depth``), i.e. ``run_forever`` has started.
* ``mcp``: the Streamable HTTP endpoint answers below 500 without credentials (it must reject the
  anonymous request, so 401 is the healthy answer).

Standard library only, loopback only, no credentials, no output on success. Exit 0 = healthy.
"""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request

TIMEOUT_S = 4.0


def _status(url: str, *, method: str = "GET") -> tuple[int, bytes]:
    request = urllib.request.Request(url, method=method, headers={"Accept": "application/json, text/event-stream"})  # noqa: S310 - fixed loopback URL
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310 - fixed loopback URL
            return int(response.status), response.read(1_048_576)
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def check_api() -> bool:
    port = int(os.environ.get("BUGCLONE_PORT", "7460"))
    status, _ = _status(f"http://127.0.0.1:{port}/healthz")
    return status == 200


def check_worker() -> bool:
    port = int(os.environ.get("BUGCLONE_ORCHESTRATOR_METRICS_PORT", "9464"))
    status, body = _status(f"http://127.0.0.1:{port}/metrics")
    return status == 200 and b"bugclone_queue_depth" in body


def check_mcp() -> bool:
    port = int(os.environ.get("BUGCLONE_MCP_PORT", "7462"))
    status, _ = _status(f"http://127.0.0.1:{port}/mcp")
    return 0 < status < 500


CHECKS = {"api": check_api, "worker": check_worker, "mcp": check_mcp}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in CHECKS:
        print(f"usage: healthcheck.py {'|'.join(sorted(CHECKS))}", file=sys.stderr)
        return 2
    try:
        healthy = CHECKS[argv[0]]()
    except (OSError, ValueError) as exc:
        print(f"unhealthy: {type(exc).__name__}", file=sys.stderr)
        return 1
    if not healthy:
        print("unhealthy", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
