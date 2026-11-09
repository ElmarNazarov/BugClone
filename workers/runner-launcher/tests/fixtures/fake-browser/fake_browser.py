"""Stand-in for bugclone/browser-runner implementing only its CLI and file I/O contract (guide §6).

Takes ``--plan``/``--out``/``--timeout-ms`` like the real runner, "visits" each goto URL with
urllib (proving it runs on the sandbox network), writes a fake screenshot per item and the result.
A ``probe`` key reports what the container saw (uid, read-only rootfs, actor header names only).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--plan", required=True)
parser.add_argument("--out", required=True)
parser.add_argument("--timeout-ms", type=int, default=None)
try:
    args = parser.parse_args()
except SystemExit:
    sys.exit(64)


def writable(path: str) -> bool:
    try:
        with open(path, "wb") as fh:
            fh.write(b"x")
    except OSError:
        return False
    os.remove(path)
    return True


plan = json.load(open(args.plan, encoding="utf-8"))
artifacts = plan["artifacts_dir"]
os.makedirs(artifacts, exist_ok=True)
actors = plan.get("actors") or {}
observations = []
details = []
screenshots = []
for n, item in enumerate(plan["items"]):
    action = item["action"]
    base = plan["base_urls"][action["service"]]
    headers = (actors.get(action.get("actor") or "") or {}).get("extra_http_headers") or {}
    for step_index, step in enumerate(action["steps"]):
        obs = {
            "phase": item["phase"],
            "action_index": item["action_index"],
            "step_index": step_index,
            "action": step["action"],
            "ok": True,
            "browser": action["browser"],
        }
        if step["action"] == "goto":
            request = urllib.request.Request(base + step["url"], headers=headers)
            with urllib.request.urlopen(request, timeout=10) as resp:
                obs["text"] = resp.read().decode()
                obs["url"] = step["url"]
        if step["action"] == "screenshot":
            obs["screenshot_ref"] = f"shot-{n}"
        observations.append(obs)
        details.append(
            {
                "phase": item["phase"],
                "action_index": item["action_index"],
                "step_index": step_index,
                "text_truncated": n == 1,
            }
        )
    data = f"png-{n}".encode()
    path = f"{artifacts}/shot-{n}.png"
    with open(path, "wb") as fh:
        fh.write(data)
    digest = hashlib.sha256(data).hexdigest() if n == 0 else "0" * 64
    screenshots.append({"name": f"shot-{n}", "sha256": digest, "path": path})
probe = {
    "uid": os.getuid(),
    "gid": os.getgid(),
    "timeout_ms": args.timeout_ms,
    "rootfs_writable": writable("/opt/bctest-probe"),
    "in_writable": writable("/in/bctest-probe"),
    "tmp_writable": writable("/tmp/bctest-probe"),
    "actor_headers": {name: sorted(entry.get("extra_http_headers") or {}) for name, entry in actors.items()},
}
result = {
    "observations": observations,
    "infra": {
        "browser_available": True,
        "errors": [],
        "timed_out": False,
        "runner_ok": True,
        "blocked_egress_attempts": 0,
    },
    "screenshots": screenshots,
    "details": details,
    "probe": probe,
}
with open(args.out, "w", encoding="utf-8") as fh:
    json.dump(result, fh)
