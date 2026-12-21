# SPDX-License-Identifier: Apache-2.0
"""Maintainer decisions: approve the Master revision, accept evidence, confirm decisions (SDD-01/09/11).

Usage (run by the maintainer, never by an automated agent; AGENTS.md)::

    uv run python scripts/spec/maintainer.py pending
    uv run python scripts/spec/maintainer.py approve-revision --maintainer <name>
    uv run python scripts/spec/maintainer.py accept --maintainer <name> --id NFR-02 \\
        --ref docs/evidence/evidence-benchmarks.md [--note "..."]
    uv run python scripts/spec/maintainer.py confirm-decisions --maintainer <name>

``approve-revision`` refuses when the Master no longer matches the digest in the revision manifest
(re-baseline first), records the Constitution digest next to it, and writes the maintainer's SDD-01
evidence. ``accept`` adds a maintainer item next to an automated agent's item; it accepts only
evidence whose result is ``pass`` and whose file is unchanged since it was recorded, and it never
edits the agent's item. Partial or failed evidence is fixed and re-recorded, not accepted.
``confirm-decisions`` appends the confirmation of the decision register and the ADRs to the change
log of ``docs/specifications/decisions.md``. ``pending`` lists passing evidence that waits for a
maintainer, with the command that accepts it.

The tool records decisions; it does not make them. Running it is the maintainer's act.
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
from record_evidence import record

CONSTITUTION = Path(".specify/memory/constitution.md")
DECISIONS = Path("docs/specifications/decisions.md")
ADR_DIR = Path("docs/adr")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._@-]{0,63}$")


class Refused(Exception):
    """A decision the tool will not record; the message says why."""


def _maintainer(name: str) -> str:
    name = name.strip()
    if not _NAME_RE.match(name) or name.lower().startswith(speclib.AUTOMATED_BY) or name.startswith("maintainer:"):
        raise Refused(f"--maintainer must be the maintainer's plain name, got {name!r}")
    return f"maintainer:{name}"


def _today(value: str | None) -> str:
    return value or datetime.now(UTC).date().isoformat()


def _requirements(root: Path) -> dict[str, Any]:
    data = speclib.load_requirements(root)
    reqs: dict[str, Any] = data.get("requirements") or {}
    return reqs


def approve_revision(root: Path, maintainer: str, date: str) -> str:
    manifest_path = root / speclib.REVISION_MANIFEST
    manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    master = speclib.parse_master(root / speclib.MASTER_SPEC)
    if manifest.get("sha256") != master.sha256:
        raise Refused(
            "the Master spec differs from the revision manifest; re-baseline the revision before approving it"
        )
    constitution = root / CONSTITUTION
    if not constitution.is_file():
        raise Refused(f"{CONSTITUTION.as_posix()} is missing")
    manifest.update(
        {
            "approved": True,
            "approved_by": maintainer,
            "approved_at": date,
            "constitution": {"path": CONSTITUTION.as_posix(), "sha256": speclib.file_digest(constitution)},
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    if "SDD-01" in _requirements(root):
        item = {
            "kind": "review",
            "ref": speclib.REVISION_MANIFEST.as_posix(),
            "sha256": speclib.file_digest(manifest_path),
            "recorded": date,
            "result": "pass",
            "by": maintainer,
            "accepted": True,
            "note": f"Master revision {manifest.get('revision')} and the Constitution approved by the maintainer",
        }
        record(root, "SDD-01", item, replace=True)
    return f"approved Master revision {manifest.get('revision')} (sha256 {master.sha256[:12]}) as {maintainer}"


def accept(root: Path, maintainer: str, req_id: str, ref: str, date: str, note: str | None) -> str:
    entry = _requirements(root).get(req_id)
    if entry is None:
        raise Refused(f"{req_id} is not in {speclib.REQUIREMENTS_FILE.as_posix()}")
    items = [i for i in entry.get("evidence") or [] if isinstance(i, dict) and i.get("ref") == ref]
    if not items:
        raise Refused(f"{req_id} has no evidence item for {ref}")
    current = speclib.file_digest(root / ref) if (root / ref).is_file() else None
    passing = [i for i in items if i.get("result") == "pass"]
    if not passing:
        results = ", ".join(sorted({str(i.get("result")) for i in items}))
        raise Refused(f"only passing evidence can be accepted; {ref} is {results}: fix it and record it again")
    fresh = [i for i in passing if i.get("sha256") == current]
    if not fresh:
        raise Refused(f"{ref} changed after it was recorded; record it again before accepting it")
    if any(i.get("accepted") is True and i.get("by") == maintainer for i in fresh):
        return f"{req_id}: {ref} is already accepted by {maintainer}"
    source = fresh[-1]
    item: dict[str, Any] = {
        "kind": source["kind"],
        "ref": ref,
        "sha256": current,
        "recorded": date,
        "result": "pass",
        "by": maintainer,
        "accepted": True,
    }
    if note:
        item["note"] = note
    record(root, req_id, item, replace=False)
    return f"{req_id}: accepted {ref} as {maintainer}"


def confirm_decisions(root: Path, maintainer: str, date: str) -> str:
    path = root / DECISIONS
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    decisions = sorted(set(re.findall(r"^\| (DEC-\d+) \|", text, re.M)))
    adrs = sorted(p.name[:4] for p in (root / ADR_DIR).glob("[0-9][0-9][0-9][0-9]-*.md"))
    if not decisions and not adrs:
        raise Refused("no decisions or ADRs to confirm")
    if "## Change log" not in text:
        raise Refused(f"{DECISIONS.as_posix()} has no change log table")
    name = maintainer.removeprefix("maintainer:")
    row = (
        f"| {date} | Maintainer {name} confirmed decisions {', '.join(decisions) or 'none'} "
        f"and ADRs {', '.join(adrs) or 'none'} (SDD-09, Master §20.7). |\n"
    )
    if row in text:
        return "the decision register is already confirmed with this content"
    path.write_text(text.rstrip("\n") + "\n" + row, encoding="utf-8", newline="\n")
    return f"confirmed {len(decisions)} decisions and {len(adrs)} ADRs as {maintainer}"


def pending(root: Path) -> list[str]:
    lines: list[str] = []
    for req_id, entry in sorted(_requirements(root).items(), key=lambda kv: speclib.id_sort_key(kv[0])):
        items = [i for i in entry.get("evidence") or [] if isinstance(i, dict)]
        accepted = {i.get("ref") for i in items if speclib.evidence_accepted(i)}
        for item in items:
            ref = item.get("ref")
            if item.get("result") != "pass" or ref in accepted:
                continue
            fresh = (root / str(ref)).is_file() and speclib.file_digest(root / str(ref)) == item.get("sha256")
            state = "" if fresh else "  (file changed: record it again first)"
            lines.append(
                f"{req_id}: {ref} - {item.get('note', '')}{state}\n"
                f"    uv run python scripts/spec/maintainer.py accept --maintainer <name> --id {req_id} --ref {ref}"
            )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record maintainer decisions (SDD-01, SDD-09, SDD-11).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("pending", "approve-revision", "accept", "confirm-decisions"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--root", type=Path, default=speclib.repo_root())
        if name != "pending":
            cmd.add_argument("--maintainer", required=True, help="the maintainer's name")
            cmd.add_argument("--date", default=None, help="decision date (default: today, UTC)")
        if name == "accept":
            cmd.add_argument("--id", dest="req_id", required=True)
            cmd.add_argument("--ref", required=True)
            cmd.add_argument("--note", default=None)
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    try:
        if args.command == "pending":
            lines = pending(root)
            print("\n".join(lines) if lines else "no passing evidence waits for acceptance")
            return 0
        who = _maintainer(args.maintainer)
        date = _today(args.date)
        if args.command == "approve-revision":
            message = approve_revision(root, who, date)
        elif args.command == "accept":
            message = accept(root, who, args.req_id, Path(args.ref).as_posix(), date, args.note)
        else:
            message = confirm_decisions(root, who, date)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
