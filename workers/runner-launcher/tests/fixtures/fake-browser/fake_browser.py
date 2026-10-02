"""Stand-in for bugclone/browser-runner implementing only its file I/O contract (guide §6).

Reads /in/ui-plan.json, "visits" each goto URL with urllib (proving it runs on the sandbox
network), writes a fake screenshot per item and /out/ui-result.json.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.request

plan = json.load(open("/in/ui-plan.json", encoding="utf-8"))
artifacts = plan["artifacts_dir"]
os.makedirs(artifacts, exist_ok=True)
observations = []
screenshots = []
for n, item in enumerate(plan["items"]):
    action = item["action"]
    base = plan["base_urls"][action["service"]]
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
            with urllib.request.urlopen(base + step["url"], timeout=10) as resp:
                obs["text"] = resp.read().decode()
                obs["url"] = step["url"]
        observations.append(obs)
    data = f"png-{n}".encode()
    path = f"{artifacts}/shot-{n}.png"
    with open(path, "wb") as fh:
        fh.write(data)
    digest = hashlib.sha256(data).hexdigest() if n == 0 else "0" * 64
    screenshots.append({"name": f"shot-{n}", "sha256": digest, "path": path})
result = {"observations": observations, "infra": {"browser_available": True, "errors": []}, "screenshots": screenshots}
with open("/out/ui-result.json", "w", encoding="utf-8") as fh:
    json.dump(result, fh)
