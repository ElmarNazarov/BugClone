# SPDX-License-Identifier: Apache-2.0
"""Export the JSON Schema of ``bugclone.app.yaml``.

Usage: ``uv run bugclone-export-app-schema`` (writes the committed copy) or ``--check`` (exit 1 on drift).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from bugclone_adapter_sdk.app_manifest import AppManifest

SCHEMA_FILENAME = "bugclone.app.schema.json"
SCHEMA_ID = "https://bugclone.dev/schemas/bugclone.app.schema.json"


def app_manifest_json_schema() -> dict[str, Any]:
    schema = AppManifest.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = SCHEMA_ID
    schema["title"] = "BugClone app manifest (bugclone.app.yaml)"
    schema["description"] = (
        "Optional self-description of an application source for BugClone app adapters. "
        "Never contains secret values: credentials are runtime-injected env_keys or seed-time test tokens."
    )
    return schema


def render() -> str:
    return json.dumps(app_manifest_json_schema(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def default_schema_path() -> Path:
    """``packages/adapter-sdk/schemas/bugclone.app.schema.json`` (source checkout layout)."""
    return Path(__file__).resolve().parents[2] / "schemas" / SCHEMA_FILENAME


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None, help="output file (default: the committed copy)")
    parser.add_argument("--check", action="store_true", help="fail if the committed file differs (drift)")
    args = parser.parse_args(argv)
    path: Path = args.out or default_schema_path()
    text = render()
    if args.check:
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            print(f"schema drift detected: {path}", file=sys.stderr)
            return 1
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
