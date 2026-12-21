# SPDX-License-Identifier: Apache-2.0
"""Command line: ``python -m bugclone_media validate|tools|observe|extract-zip|image-build`` printing JSON.

Exit codes follow ``bugclone_domain.enums.ExitCode``: 0 OK, 14 DENIED (content rejected),
13 INFRA_OR_CONFIG (bad arguments or unreadable input).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from bugclone_domain.enums import ArtifactRole, ExitCode
from bugclone_domain.models.policy import UploadLimits
from bugclone_media.archive import safe_extract_zip
from bugclone_media.errors import MediaRejectedError, UnsafeArchiveError
from bugclone_media.observations import extract_observations
from bugclone_media.tools import MEDIA_IMAGE_TAG, ToolUnavailableError, build_image, tool_availability
from bugclone_media.validate import validate_upload, validate_upload_isolated


def _print(payload: Any) -> None:
    """Write UTF-8 JSON regardless of the console code page (Windows consoles default to cp1252)."""
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str) + "\n").encode("utf-8")
    sys.stdout.flush()
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _limits(raw: str | None) -> UploadLimits:
    return UploadLimits.model_validate_json(raw) if raw else UploadLimits()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugclone-media", description="BugClone media worker utilities")
    sub = parser.add_subparsers(dest="command", required=True)
    roles = [r.value for r in ArtifactRole]

    validate = sub.add_parser("validate", help="validate an upload for an artifact role")
    validate.add_argument("file", type=Path)
    validate.add_argument("--role", required=True, choices=roles)
    validate.add_argument("--declared", default=None, help="declared media type (Content-Type)")
    validate.add_argument("--filename", default=None, help="original file name (text type hint only)")
    validate.add_argument("--limits-json", default=None, help="UploadLimits as JSON")
    validate.add_argument("--isolated", action="store_true", help="run decoders in a child process with a timeout")
    validate.add_argument("--timeout", type=float, default=120.0)

    sub.add_parser("tools", help="report ffmpeg/ffprobe/tesseract availability")

    observe = sub.add_parser("observe", help="extract observations from a validated artifact")
    observe.add_argument("file", type=Path)
    observe.add_argument("--role", required=True, choices=roles)
    observe.add_argument("--media-type", required=True)
    observe.add_argument("--case-id", required=True)
    observe.add_argument("--artifact-id", required=True)
    observe.add_argument("--report-text-file", type=Path, default=None)
    observe.add_argument("--limits-json", default=None)

    extract = sub.add_parser("extract-zip", help="safely extract a zip archive into an empty directory")
    extract.add_argument("file", type=Path)
    extract.add_argument("dest", type=Path)
    extract.add_argument("--limits-json", default=None)
    extract.add_argument("--allow-nested", action="store_true")

    image = sub.add_parser("image-build", help="build the media tools container image (ffmpeg + tesseract)")
    image.add_argument("--repo-root", type=Path, default=Path.cwd(), help="repository root (default: cwd)")
    image.add_argument("--tag", default=MEDIA_IMAGE_TAG, help="pinned image tag (never latest)")
    image.add_argument("--timeout", type=float, default=1800.0)
    return parser


def _image_build(args: argparse.Namespace) -> int:
    try:
        proc = build_image(repo_root=args.repo_root, tag=args.tag, timeout_s=args.timeout)
    except (ValueError, FileNotFoundError, ToolUnavailableError) as exc:
        _print({"ok": False, "code": "image_build_unavailable", "reason": str(exc)})
        return int(ExitCode.INFRA_OR_CONFIG)
    except subprocess.TimeoutExpired:
        _print({"ok": False, "code": "image_build_timeout", "reason": f"docker build exceeded {args.timeout:.0f}s"})
        return int(ExitCode.INFRA_OR_CONFIG)
    tail = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-20:]
    payload = {"ok": proc.returncode == 0, "tag": args.tag, "returncode": proc.returncode, "log_tail": tail}
    if proc.returncode == 0:
        payload["next"] = f"set BUGCLONE_MEDIA_IMAGE={args.tag}"
    _print(payload)
    return int(ExitCode.OK if proc.returncode == 0 else ExitCode.INFRA_OR_CONFIG)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        limits = _limits(getattr(args, "limits_json", None))
    except ValidationError:
        _print({"ok": False, "code": "invalid_limits", "reason": "--limits-json is not a valid UploadLimits document"})
        return int(ExitCode.INFRA_OR_CONFIG)
    if args.command == "image-build":
        return _image_build(args)
    if args.command == "tools":
        _print([report.model_dump(mode="json") for report in tool_availability()])
        return int(ExitCode.OK)
    if args.command == "validate":
        role = ArtifactRole(args.role)
        if args.isolated:
            report = validate_upload_isolated(
                args.file,
                declared_media_type=args.declared,
                role=role,
                limits=limits,
                filename=args.filename,
                timeout_s=args.timeout,
            )
        else:
            report = validate_upload(
                args.file, declared_media_type=args.declared, role=role, limits=limits, filename=args.filename
            )
        _print(report.model_dump(mode="json"))
        return int(ExitCode.OK if report.ok else ExitCode.DENIED)
    if args.command == "observe":
        report_text = (
            args.report_text_file.read_text(encoding="utf-8", errors="replace") if args.report_text_file else None
        )
        try:
            observations = extract_observations(
                case_id=args.case_id,
                artifact_id=args.artifact_id,
                role=ArtifactRole(args.role),
                path=args.file,
                media_type=args.media_type,
                report_text=report_text,
                limits=limits,
            )
        except MediaRejectedError as exc:
            _print({"ok": False, "code": exc.reason_code, "reason_code": exc.reason_code, "reason": str(exc)})
            return int(ExitCode.DENIED)
        except OSError as exc:
            _print({"ok": False, "code": "unreadable", "reason_code": "unreadable", "reason": type(exc).__name__})
            return int(ExitCode.INFRA_OR_CONFIG)
        _print([o.model_dump(mode="json") for o in observations])
        return int(ExitCode.OK)
    try:
        files = safe_extract_zip(args.file, args.dest, limits=limits, allow_nested=args.allow_nested)
    except UnsafeArchiveError as exc:
        _print({"ok": False, "code": exc.reason_code, "reason_code": exc.reason_code, "reason": str(exc)})
        return int(ExitCode.DENIED)
    _print({"ok": True, "files": files})
    return int(ExitCode.OK)
