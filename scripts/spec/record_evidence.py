# SPDX-License-Identifier: Apache-2.0
"""Record an evidence file for a requirement in ``specs/requirements.yaml`` (SDD-11, Master §20.5).

Usage::

    uv run python scripts/spec/record_evidence.py --id NFR-26 --kind inspection \\
        --ref docs/evidence/evidence-cve-scan.md --result fail [--by "automated agent"] \\
        [--note "..."] [--recorded 2026-12-20] [--replace] [--root PATH]

The evidence file must exist in the repository; its SHA-256 (LF-normalised, as ``validate.py``
checks it) and the recording date are stored with the item, so a later edit of the file is detected
as drift. The script never sets ``accepted``: acceptance is a maintainer decision written by hand
(``accepted: true`` with ``by: maintainer:<name>``), and ``validate.py`` rejects it for evidence
produced by an automated agent. The requirement's ``status`` is not changed.

The edit is textual: only the ``evidence:`` field of the requirement changes, comments and the
layout of the rest of the file are kept. ``--replace`` drops earlier items with the same ``ref``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import speclib
import yaml


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(str(value), ensure_ascii=False)  # a JSON string is a valid YAML double-quoted scalar


def render_item(item: dict[str, Any]) -> str:
    order = ("kind", "ref", "sha256", "recorded", "result", "by", "accepted", "note")
    fields = ", ".join(f"{key}: {_scalar(item[key])}" for key in order if key in item)
    return f"      - {{{fields}}}"


def record(root: Path, req_id: str, item: dict[str, Any], *, replace: bool) -> list[dict[str, Any]]:
    path = root / speclib.REQUIREMENTS_FILE
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    entry = (data.get("requirements") or {}).get(req_id)
    if entry is None:
        raise SystemExit(f"error: {req_id} is not in {speclib.REQUIREMENTS_FILE.as_posix()}")
    existing = [e for e in entry.get("evidence") or [] if not (replace and e.get("ref") == item["ref"])]
    items = [*existing, item]
    block = re.search(rf"^  {re.escape(req_id)}:\n((?:    .*\n|      .*\n)+)", text, re.M)
    if block is None:
        raise SystemExit(f"error: cannot locate the {req_id} block")
    body = block.group(1)
    field_re = re.compile(r"^    evidence:(?: \[\])?\n(?:      .*\n)*", re.M)
    match = field_re.search(body)
    rendered = "    evidence:\n" + "".join(render_item(i) + "\n" for i in items)
    new_body = body[: match.start()] + rendered + body[match.end() :] if match else body + rendered
    updated = text[: block.start(1)] + new_body + text[block.end(1) :]
    check = yaml.safe_load(updated)["requirements"][req_id]["evidence"]
    if check != items:
        raise SystemExit("error: the edit did not round-trip; requirements.yaml left unchanged")
    path.write_text(updated, encoding="utf-8", newline="\n")
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record immutable evidence for a requirement.")
    parser.add_argument("--root", type=Path, default=speclib.repo_root())
    parser.add_argument("--id", dest="req_id", required=True)
    parser.add_argument("--kind", required=True, choices=list(speclib.VERIFICATION_METHODS))
    parser.add_argument("--ref", required=True, help="repository-relative path of the evidence file")
    parser.add_argument("--result", required=True, choices=list(speclib.EVIDENCE_RESULTS))
    parser.add_argument("--by", default=speclib.AUTOMATED_BY)
    parser.add_argument("--note", default=None)
    parser.add_argument("--recorded", default=None, help="date (default: today, UTC)")
    parser.add_argument("--replace", action="store_true", help="replace earlier items with the same ref")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    if not speclib.is_repo_ref(args.ref) or not (root / args.ref).is_file():
        print(f"error: {args.ref} is not an existing repository file", file=sys.stderr)
        return 2
    item: dict[str, Any] = {
        "kind": args.kind,
        "ref": Path(args.ref).as_posix(),
        "sha256": speclib.file_digest(root / args.ref),
        "recorded": args.recorded or datetime.now(UTC).date().isoformat(),
        "result": args.result,
        "by": args.by,
        "accepted": False,
    }
    if args.note:
        item["note"] = args.note
    items = record(root, args.req_id, item, replace=args.replace)
    print(f"{args.req_id}: {len(items)} evidence item(s); recorded {item['ref']} ({item['result']}, not accepted)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
